"""Regression tests for engine error handling and shared-state locking."""

import json
import queue
import threading
import time
from types import SimpleNamespace

import pytest
from pysgf import GoGame

from katrain.core.ai import STRATEGY_REGISTRY, AIStrategy, AnalysisDiscardedException, generate_ai_move
from katrain.core.base_katrain import KaTrainBase
from katrain.core.constants import ANALYSIS_FORMAT_VERSION, SGF_INTERNAL_COMMENTS_MARKER
from katrain.core.engine import BaseEngine, KataGoEngine
from katrain.core.game import BaseGame, Game, IllegalMoveException, KaTrainSGF, Move
from katrain.core.game_node import GameNode, analysis_dumps
from katrain.core.remote_engine import RemoteKataGoEngine


class MockKaTrain(KaTrainBase):
    pass


class MockEngine:
    def request_analysis(self, *args, **kwargs):
        pass


class StubEngine(KataGoEngine):
    """A KataGoEngine with the bookkeeping set up but no subprocess."""

    def __init__(self, katrain):
        BaseEngine.__init__(self, katrain, {})
        self.allow_recovery = False
        self.queries = {}
        self.scheduled_queries = {}
        self.ponder_query = None
        self.query_counter = 0
        self.katago_process = None
        self.base_priority = 0
        self.query_generation = 0
        self.write_queue = queue.Queue()
        self.thread_lock = threading.RLock()
        self.analysis_thread = self.stderr_thread = self.write_stdin_thread = None


@pytest.fixture
def katrain():
    return MockKaTrain(force_package_config=True, debug_level=0)


class TestEngineErrors:
    def test_base_on_error_accepts_shared_call_signature(self, katrain):
        engine = BaseEngine(katrain, {})
        engine.on_error("some message", "SOME-CODE")

    def test_missing_exe_reports_error_and_returns_none(self, katrain):
        engine = BaseEngine(katrain, {})
        errors = []
        engine.on_error = lambda message, code=None, allow_popup=True: errors.append((message, code))
        assert engine.get_engine_path("/nonexistent/dir/katago-does-not-exist") is None
        assert errors and errors[0][1] == "KATAGO-EXE"

    def test_bundled_macos_exe_used_on_apple_silicon(self, katrain, monkeypatch, tmp_path):
        bundled = tmp_path / "katago-osx"
        bundled.write_bytes(b"")

        import katrain.core.engine as engine_module

        monkeypatch.setattr(engine_module, "kivy_platform", "macosx")
        monkeypatch.setattr(engine_module, "find_package_resource", lambda path: str(bundled))

        engine = BaseEngine(katrain, {})
        assert engine.get_engine_path("") == str(bundled)


class TestEngineSharedState:
    def test_on_new_game_clears_queries_in_place(self, katrain):
        engine = StubEngine(katrain)
        engine.queries["QUERY:1"] = (None, None, 0.0, None, None)
        queries, write_queue = engine.queries, engine.write_queue
        engine.write_queue.put(({"id": "PENDING"}, None, None, None, None, engine.query_generation))

        engine.on_new_game()

        assert engine.queries is queries
        assert engine.write_queue is write_queue
        assert not engine.queries
        queued = []
        while not engine.write_queue.empty():
            queued.append(engine.write_queue.get_nowait()[0])
        assert [{"action": "terminate", "terminateId": "QUERY:1"}] == queued

    def test_restart_clears_queries_in_place(self, katrain):
        engine = StubEngine(katrain)
        engine.queries["QUERY:1"] = (None, None, 0.0, None, None)
        queries = engine.queries
        engine.start = lambda: None
        engine.restart()
        assert engine.queries is queries and not engine.queries

    def test_terminate_queries_is_reentrant(self, katrain):
        engine = StubEngine(katrain)
        node = object()
        engine.queries["QUERY:1"] = (None, None, 0.0, None, node)

        done = threading.Event()
        threading.Thread(target=lambda: (engine.terminate_queries(), done.set()), daemon=True).start()
        assert done.wait(timeout=5), "terminate_queries deadlocked"
        assert "QUERY:1" not in engine.queries

    def test_stop_pondering_is_reentrant_under_lock(self, katrain):
        engine = StubEngine(katrain)
        engine.ponder_query = {"id": "QUERY:7"}

        done = threading.Event()

        def call_under_lock():
            with engine.thread_lock:
                engine.stop_pondering()
            done.set()

        threading.Thread(target=call_under_lock, daemon=True).start()
        assert done.wait(timeout=5), "stop_pondering deadlocked"
        assert engine.ponder_query is None

    def test_is_idle_and_queries_remaining(self, katrain):
        engine = StubEngine(katrain)
        assert engine.is_idle() and engine.queries_remaining() == 0
        engine.queries["QUERY:1"] = (None, None, 0.0, None, None)
        assert not engine.is_idle() and engine.queries_remaining() == 1


class TestGameLocking:
    def test_play_is_reentrant_on_illegal_move(self, katrain):
        game = Game(katrain, MockEngine(), move_tree=GameNode(properties={"SZ": 19}))
        game.play(Move.from_gtp("D4", player="B"))
        with pytest.raises(IllegalMoveException):
            game.play(Move.from_gtp("D4", player="W"))
        assert 1 == len(game.stones)
        assert 1 == game.current_node.depth

    def test_concurrent_play_and_navigation_keeps_board_consistent(self, katrain):
        game = Game(katrain, MockEngine(), move_tree=GameNode(properties={"SZ": 19}))
        coords = [f"{c}{r}" for c in "ABCDEFGH" for r in range(1, 9)]
        errors = []

        def play_moves():
            try:
                for i, gtp in enumerate(coords):
                    game.play(Move.from_gtp(gtp, player="BW"[i % 2]))
            except Exception as e:
                errors.append(e)

        def navigate():
            try:
                for _ in range(200):
                    game.set_current_node(game.current_node)
                    len(game.stones)
                    game.prisoner_count
            except Exception as e:
                errors.append(e)

        threads = [threading.Thread(target=play_moves), threading.Thread(target=navigate)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(timeout=30)
        assert not any(t.is_alive() for t in threads), "board operations deadlocked"
        assert not errors, errors
        expected = BaseGame(katrain, move_tree=game.root)
        expected.set_current_node(game.current_node)
        assert set(expected.stones) == set(game.stones)


class TestGameTreeAnalysis:
    @staticmethod
    def scheduling_game(katrain, monkeypatch, remote):
        root = GameNode(properties={"SZ": 19})
        main = GameNode(parent=root, move=Move((0, 0), player="B"))
        variation = GameNode(parent=root, move=Move((1, 0), player="B"))
        deeper = GameNode(parent=variation, move=Move((2, 0), player="W"))
        if remote:
            engine = RemoteKataGoEngine.__new__(RemoteKataGoEngine)
            StubEngine.__init__(engine, katrain)
            engine.sent_payloads = {}
            engine.ws_send_lock = threading.Lock()
            engine._closing = False
            engine._conn_id = 1
        else:
            engine = StubEngine(katrain)
        engine.config = {
            "max_visits": 500,
            "fast_visits": 20,
            "_enable_ownership": False,
            "wide_root_noise": 0,
            "max_time": 10,
        }
        engine.override_settings = {}
        with monkeypatch.context() as patch:
            patch.setattr(threading.Thread, "start", lambda thread: thread.run())
            game = Game(katrain, engine, move_tree=root)
        return game, engine, main, variation, deeper

    @staticmethod
    def start_writer(engine):
        messages = queue.Queue()

        class Sink:
            def write(self, payload):
                messages.put(json.loads(payload))

            def flush(self):
                pass

            def send(self, payload):
                messages.put(json.loads(payload))

        if isinstance(engine, RemoteKataGoEngine):
            engine.ws = Sink()
            writer = threading.Thread(target=engine._write_stdin_thread, args=(1,), daemon=True)
        else:
            engine.katago_process = SimpleNamespace(stdin=Sink())
            writer = threading.Thread(target=engine._write_stdin_thread, daemon=True)
        writer.start()
        return writer, messages

    @staticmethod
    def stop_writer(engine, writer):
        if isinstance(engine, RemoteKataGoEngine):
            engine._closing = True
        else:
            engine.katago_process = None
        writer.join(timeout=5)
        assert not writer.is_alive()

    @pytest.mark.parametrize("remote", [False, True], ids=["local", "remote"])
    @pytest.mark.parametrize("state", ["queued", "sent", "completed"])
    def test_selecting_fast_variation_ancestor_requests_full_visits(self, katrain, monkeypatch, remote, state):
        game, engine, _, ancestor, deeper = self.scheduling_game(katrain, monkeypatch, remote)
        game.set_current_node(deeper)
        assert ancestor.analysis_visits_requested == 20
        old_query, old_callback, *_ = next(item for item in list(engine.write_queue.queue) if item[4] is ancestor)
        writer = None
        try:
            if state != "queued":
                writer, messages = self.start_writer(engine)
                initial = [messages.get(timeout=5) for _ in range(4)]
                assert initial[-1]["id"] == old_query["id"]
            if state == "completed":
                with engine.thread_lock:
                    engine.queries.pop(old_query["id"])
                    if remote:
                        engine.sent_payloads.pop(old_query["id"])
                old_callback({"rootInfo": {"visits": 20}, "moveInfos": []}, False)
            game.set_current_node(ancestor)
            game.set_current_node(ancestor)
            assert ancestor.analysis_visits_requested == 500
            if state != "completed":
                old_callback({}, False)  # A late result from the superseded request must be ignored.
            else:
                assert ancestor.root_visits == 20
            if state == "queued":
                writer, messages = self.start_writer(engine)
            sent = [messages.get(timeout=5) for _ in range({"queued": 4, "sent": 2, "completed": 1}[state])]
            assert sent[-1]["maxVisits"] == 500
            assert sent[-1]["priority"] == 1000
            if state == "sent":
                assert sent[-2]["terminateId"] == old_query["id"]
                assert old_query["id"] not in engine.queries
                if remote:
                    assert old_query["id"] not in engine.sent_payloads
        finally:
            if writer:
                self.stop_writer(engine, writer)
        assert messages.empty()
        assert engine.write_queue.empty()

    @pytest.mark.parametrize("remote", [False, True], ids=["local", "remote"])
    @pytest.mark.parametrize("already_sent", [False, True], ids=["queued", "sent"])
    def test_selecting_pending_main_line_promotes_priority(self, katrain, monkeypatch, remote, already_sent):
        game, engine, main, _, _ = self.scheduling_game(katrain, monkeypatch, remote)
        old_query, old_callback, *_ = next(item for item in list(engine.write_queue.queue) if item[4] is main)
        assert old_query["priority"] == -100
        writer = None
        try:
            if already_sent:
                writer, messages = self.start_writer(engine)
                initial = [messages.get(timeout=5) for _ in range(2)]
                assert initial[-1]["id"] == old_query["id"]
            game.set_current_node(main)
            game.set_current_node(main)
            old_callback({}, False)
            if not already_sent:
                writer, messages = self.start_writer(engine)
            sent = [messages.get(timeout=5) for _ in range(2)]
            assert sent[-1]["priority"] == 1000
            assert sent[-1]["maxVisits"] == 500
            if already_sent:
                assert sent[-2]["terminateId"] == old_query["id"]
                assert old_query["id"] not in engine.queries
                if remote:
                    assert old_query["id"] not in engine.sent_payloads
        finally:
            if writer:
                self.stop_writer(engine, writer)
        assert messages.empty()
        assert engine.write_queue.empty()

    def test_analysis_starts_with_main_line_and_analyzes_variation_on_navigation(self, katrain):
        from katrain.core.constants import PRIORITY_DEFAULT, PRIORITY_GAME_ANALYSIS

        class RecordingEngine:
            def __init__(self):
                self.requested = []
                self.request_kwargs = {}
                self.lock = threading.Lock()
                self.main_line_requested = threading.Event()

            def request_analysis(self, node, **kwargs):
                node.analysis_visits_requested = max(node.analysis_visits_requested, 1)
                with self.lock:
                    self.requested.append(node)
                    self.request_kwargs[node] = kwargs
                    if len(self.requested) == 3:
                        self.main_line_requested.set()

        root = GameNode(properties={"SZ": 19})
        main_one = GameNode(parent=root, move=Move((0, 0), player="B"))
        main_two = GameNode(parent=main_one, move=Move((1, 0), player="W"))
        variation_one = GameNode(parent=root, move=Move((2, 0), player="B"))
        variation_two = GameNode(parent=variation_one, move=Move((3, 0), player="W"))
        engine = RecordingEngine()

        game = Game(katrain, engine, move_tree=root)
        assert engine.main_line_requested.wait(timeout=5), "main-line analysis was not scheduled"
        assert engine.requested == [root, main_one, main_two]

        game.set_current_node(variation_two)
        assert engine.requested == [root, main_one, main_two, variation_two, variation_one]
        assert engine.request_kwargs[variation_two]["priority"] == PRIORITY_DEFAULT
        assert engine.request_kwargs[variation_two]["analyze_fast"] is False
        assert engine.request_kwargs[variation_one]["priority"] == PRIORITY_GAME_ANALYSIS
        assert engine.request_kwargs[variation_one]["analyze_fast"] is True

    def test_save_preserves_saved_analysis_on_unvisited_variation(self, katrain, monkeypatch, tmp_path):
        board_size = 9
        root = GameNode(properties={"SZ": board_size, "KTV": 1})
        main_line = GameNode(parent=root, move=Move((0, 0), player="B"))
        variation = GameNode(parent=root, move=Move((1, 0), player="W"))

        main_analysis = {
            "moves": {},
            "root": {"visits": 10, "scoreLead": 1.0},
            "ownership": [0.0] * (board_size * board_size),
            "policy": [0.0] * (board_size * board_size + 1),
            "completed": True,
        }
        variation_analysis = {
            "moves": {},
            "root": {"visits": 20, "scoreLead": 2.0},
            "ownership": [0.0] * (board_size * board_size),
            "policy": [0.0] * (board_size * board_size + 1),
            "completed": True,
        }
        main_line.add_list_property("KT", analysis_dumps(main_analysis))
        variation.add_list_property("KT", analysis_dumps(variation_analysis))
        assert "KT" not in variation.properties

        source_path = tmp_path / "source_branched.sgf"
        source_path.write_text(root.sgf(save_analysis=True), encoding="utf-8")

        loaded_root = KaTrainSGF.parse_file(str(source_path))
        with monkeypatch.context() as patch:
            patch.setattr(threading.Thread, "start", lambda thread: thread.run())
            game = Game(katrain, MockEngine(), move_tree=loaded_root)

        loaded_main = next(
            node for node in game.root.nodes_in_tree if node.move is not None and node.move == main_line.move
        )
        loaded_variation = next(
            node for node in game.root.nodes_in_tree if node.move is not None and node.move == variation.move
        )
        assert loaded_main.analysis_exists
        assert not loaded_variation.analysis_exists

        # Saving with analysis enabled preserves the unvisited variation's KT data.
        saved_with_analysis = tmp_path / "saved_with_analysis.sgf"
        saved_with_analysis.write_text(game.root.sgf(save_analysis=True), encoding="utf-8")
        reopened = KaTrainSGF.parse_file(str(saved_with_analysis))
        reopened_main = next(
            node for node in reopened.nodes_in_tree if node.move is not None and node.move == main_line.move
        )
        reopened_variation = next(
            node for node in reopened.nodes_in_tree if node.move is not None and node.move == variation.move
        )
        assert reopened_main.load_analysis()
        assert reopened_main.analysis["root"]["visits"] == 10
        assert reopened_variation.load_analysis()
        assert reopened_variation.analysis["root"]["visits"] == 20

        # Saving with analysis disabled must not leak KT data back into the SGF.
        saved_without_analysis = tmp_path / "saved_without_analysis.sgf"
        saved_without_analysis.write_text(game.root.sgf(save_analysis=False), encoding="utf-8")
        reopened_clean = KaTrainSGF.parse_file(str(saved_without_analysis))
        assert all(node.analysis_from_sgf is None for node in reopened_clean.nodes_in_tree)

    @staticmethod
    def saved_analysis(board_size, score_lead, visits=20, winrate=0.5, top_move="A1"):
        return {
            "moves": {
                top_move: {
                    "move": top_move,
                    "order": 0,
                    "visits": visits,
                    "scoreLead": score_lead,
                    "winrate": winrate,
                    "prior": 0.5,
                    "pv": [top_move],
                }
            },
            "root": {"visits": visits, "scoreLead": score_lead, "winrate": winrate},
            "ownership": [0.0] * (board_size * board_size),
            "policy": [0.0] * (board_size * board_size + 1),
            "completed": True,
        }

    def test_find_next_mistake_loads_saved_variation_analysis_without_queuing(self, katrain, monkeypatch, tmp_path):
        board_size = 9
        root = GameNode(properties={"SZ": board_size})
        main_line = GameNode(parent=root, move=Move((0, 0), player="B"))
        var_one = GameNode(parent=root, move=Move((1, 0), player="B"))
        var_two = GameNode(parent=var_one, move=Move((2, 0), player="W"))
        var_mistake = GameNode(parent=var_two, move=Move((3, 0), player="B"))
        var_unanalyzed = GameNode(parent=var_mistake, move=Move((4, 0), player="W"))

        root.add_list_property("KT", analysis_dumps(self.saved_analysis(board_size, 0.0)))
        main_line.add_list_property("KT", analysis_dumps(self.saved_analysis(board_size, 0.0)))
        var_one.add_list_property("KT", analysis_dumps(self.saved_analysis(board_size, 0.0)))
        var_two.add_list_property("KT", analysis_dumps(self.saved_analysis(board_size, 0.0)))
        var_mistake.add_list_property("KT", analysis_dumps(self.saved_analysis(board_size, -5.0)))

        source_path = tmp_path / "variation_mistake.sgf"
        source_path.write_text(root.sgf(save_analysis=True), encoding="utf-8")

        requested = []

        class RecordingEngine:
            def request_analysis(self, node, **kwargs):
                requested.append(node)

        loaded_root = KaTrainSGF.parse_file(str(source_path))
        with monkeypatch.context() as patch:
            patch.setattr(threading.Thread, "start", lambda thread: thread.run())
            game = Game(katrain, RecordingEngine(), move_tree=loaded_root)

        node_by_move = {node.move: node for node in game.root.nodes_in_tree if node.move is not None}
        loaded_var_one = node_by_move[var_one.move]
        loaded_var_two = node_by_move[var_two.move]
        loaded_var_mistake = node_by_move[var_mistake.move]
        loaded_var_unanalyzed = node_by_move[var_unanalyzed.move]

        game.set_current_node(loaded_var_one)
        assert loaded_var_one.analysis_exists
        assert not loaded_var_two.analysis_exists
        assert not loaded_var_mistake.analysis_exists
        assert requested == []

        game.redo(9999, stop_on_mistake=1.5)
        assert game.current_node is loaded_var_two
        assert loaded_var_two.analysis_exists
        assert loaded_var_mistake.analysis_exists
        assert requested == []

        # Scanning past the mistake into unanalyzed moves must not queue engine work.
        game.redo(9999, stop_on_mistake=1.5)
        assert game.current_node is loaded_var_two
        assert not loaded_var_unanalyzed.analysis_exists
        assert requested == []

    def test_replaying_existing_move_uses_saved_analysis_without_query(self, katrain, monkeypatch, tmp_path):
        board_size = 9
        root = GameNode(properties={"SZ": board_size})
        main_line = GameNode(parent=root, move=Move((0, 0), player="B"))
        saved_var = GameNode(parent=root, move=Move((1, 0), player="B"))
        unanalyzed_var = GameNode(parent=root, move=Move((2, 0), player="B"))

        root.add_list_property("KT", analysis_dumps(self.saved_analysis(board_size, 0.0, visits=10)))
        main_line.add_list_property("KT", analysis_dumps(self.saved_analysis(board_size, 0.0, visits=10)))
        saved_var.add_list_property("KT", analysis_dumps(self.saved_analysis(board_size, 2.5, visits=25)))

        source_path = tmp_path / "replay_existing.sgf"
        source_path.write_text(root.sgf(save_analysis=True), encoding="utf-8")

        requested = []

        class RecordingEngine:
            def request_analysis(self, node, **kwargs):
                requested.append(node)

        loaded_root = KaTrainSGF.parse_file(str(source_path))
        with monkeypatch.context() as patch:
            patch.setattr(threading.Thread, "start", lambda thread: thread.run())
            game = Game(katrain, RecordingEngine(), move_tree=loaded_root)

        node_by_move = {node.move: node for node in game.root.nodes_in_tree if node.move is not None}
        loaded_saved_var = node_by_move[saved_var.move]
        loaded_unanalyzed_var = node_by_move[unanalyzed_var.move]
        assert not loaded_saved_var.analysis_exists
        assert requested == []

        played = game.play(saved_var.move)
        assert played is loaded_saved_var
        assert loaded_saved_var.analysis_exists
        assert loaded_saved_var.root_visits == 25
        assert loaded_saved_var.score == 2.5
        assert requested == []

        game.set_current_node(game.root)
        played_unanalyzed = game.play(unanalyzed_var.move)
        assert played_unanalyzed is loaded_unanalyzed_var
        assert requested == [loaded_unanalyzed_var]

    def test_saving_with_generated_comments_loads_unvisited_variation_kt_without_queuing(
        self, katrain, monkeypatch, tmp_path
    ):
        board_size = 9
        root = GameNode(properties={"SZ": board_size})
        main_line = GameNode(parent=root, move=Move((0, 0), player="B"))
        var_parent = GameNode(parent=root, move=Move((1, 0), player="B"))
        var_mistake = GameNode(parent=var_parent, move=Move((2, 0), player="W"))
        var_unanalyzed = GameNode(parent=var_mistake, move=Move((3, 0), player="B"))

        root.add_list_property("KT", analysis_dumps(self.saved_analysis(board_size, 0.0)))
        main_line.add_list_property("KT", analysis_dumps(self.saved_analysis(board_size, 0.0)))
        var_parent.add_list_property("KT", analysis_dumps(self.saved_analysis(board_size, 0.0, top_move="A1")))
        var_mistake.add_list_property("KT", analysis_dumps(self.saved_analysis(board_size, 5.0, top_move="B2")))

        source_path = tmp_path / "variation_comments_source.sgf"
        source_path.write_text(root.sgf(save_analysis=True), encoding="utf-8")

        requested = []

        class RecordingEngine:
            def request_analysis(self, node, **kwargs):
                requested.append(node)

        loaded_root = KaTrainSGF.parse_file(str(source_path))
        with monkeypatch.context() as patch:
            patch.setattr(threading.Thread, "start", lambda thread: thread.run())
            game = Game(katrain, RecordingEngine(), move_tree=loaded_root)

        node_by_move = {node.move: node for node in game.root.nodes_in_tree if node.move is not None}
        loaded_var_parent = node_by_move[var_parent.move]
        loaded_var_mistake = node_by_move[var_mistake.move]
        loaded_var_unanalyzed = node_by_move[var_unanalyzed.move]
        assert not loaded_var_parent.analysis_exists
        assert not loaded_var_mistake.analysis_exists

        saved_path = tmp_path / "variation_comments_out.sgf"
        game.write_sgf(
            str(saved_path),
            trainer_config={
                "save_feedback": [True, True, True, True, False, False],
                "eval_thresholds": [12, 6, 3, 1.5, 0.5, 0],
                "save_analysis": False,
                "save_marks": True,
                "eval_show_ai": True,
            },
        )
        assert requested == []
        assert not loaded_var_unanalyzed.analysis_exists

        raw_reopened = GoGame.parse_file(str(saved_path))
        raw_by_move = {node.move: node for node in raw_reopened.nodes_in_tree if node.move is not None}
        raw_mistake = raw_by_move[var_mistake.move]
        comment = raw_mistake.get_property("C", "")
        assert SGF_INTERNAL_COMMENTS_MARKER in comment
        assert "5.0" in comment
        assert raw_mistake.get_property("MA") == Move.from_gtp("A1").sgf((board_size, board_size))

    @pytest.mark.parametrize("source_ktv", ["2.0", "10.0", "invalid"])
    def test_save_skips_raw_kt_when_source_ktv_is_unsupported(self, tmp_path, source_ktv):
        board_size = 9
        root = GameNode(properties={"SZ": board_size})
        main_line = GameNode(parent=root, move=Move((0, 0), player="B"))
        variation = GameNode(parent=root, move=Move((1, 0), player="B"))
        variation.add_list_property("KT", analysis_dumps(self.saved_analysis(board_size, 2.0, visits=20)))

        # Write an SGF claiming an unsupported KTV while carrying raw KT on an unvisited variation.
        sgf_text = root.sgf(save_analysis=True).replace(
            f"KTV[{ANALYSIS_FORMAT_VERSION}]",
            f"KTV[{source_ktv}]",
            1,
        )
        source_path = tmp_path / f"future_ktv_{source_ktv}.sgf"
        source_path.write_text(sgf_text, encoding="utf-8")

        loaded_root = KaTrainSGF.parse_file(str(source_path))
        node_by_move = {node.move: node for node in loaded_root.nodes_in_tree if node.move is not None}
        loaded_main = node_by_move[main_line.move]
        loaded_variation = node_by_move[variation.move]
        assert loaded_variation.analysis_from_sgf is not None
        assert not loaded_variation.load_analysis()

        # Fresh analysis computed in the current format should still be saved, while raw unsupported KT must not.
        loaded_main.analysis = self.saved_analysis(board_size, 1.0, visits=15)

        saved_path = tmp_path / f"resaved_ktv_{source_ktv}.sgf"
        saved_path.write_text(loaded_root.sgf(save_analysis=True), encoding="utf-8")

        reopened = KaTrainSGF.parse_file(str(saved_path))
        assert reopened.get_property("KTV") == ANALYSIS_FORMAT_VERSION
        reopened_by_move = {node.move: node for node in reopened.nodes_in_tree if node.move is not None}
        assert reopened_by_move[variation.move].analysis_from_sgf is None
        assert reopened_by_move[main_line.move].load_analysis()
        assert reopened_by_move[main_line.move].root_visits == 15

    def test_main_line_upgrades_fast_ancestor_queued_by_navigation(self, katrain, monkeypatch):
        root = GameNode(properties={"SZ": 19})
        main_one = GameNode(parent=root, move=Move((0, 0), player="B"))
        main_two = GameNode(parent=main_one, move=Move((1, 0), player="W"))

        engine = StubEngine(katrain)
        engine.config = {
            "max_visits": 500,
            "fast_visits": 20,
            "_enable_ownership": False,
            "wide_root_noise": 0,
            "max_time": 10,
        }
        engine.override_settings = {}

        # Defer the startup analyze_main_line thread until after the user jumps to main_two.
        deferred = []
        with monkeypatch.context() as patch:
            patch.setattr(threading.Thread, "start", lambda thread: deferred.append(thread))
            game = Game(katrain, engine, move_tree=root)

        game.set_current_node(main_two)
        assert main_one.analysis_visits_requested == 20

        for thread in deferred:
            thread.run()

        assert main_one.analysis_visits_requested == 500
        writer, messages = self.start_writer(engine)
        try:
            sent = [messages.get(timeout=5) for _ in range(3)]
        finally:
            self.stop_writer(engine, writer)
        visits_by_turns = {msg["analyzeTurns"][0]: msg["maxVisits"] for msg in sent}
        assert visits_by_turns == {0: 500, 1: 500, 2: 500}

    def test_selecting_node_after_terminate_queries_reanalyzes(self, katrain, monkeypatch):
        game, engine, main, _, _ = self.scheduling_game(katrain, monkeypatch, remote=False)
        assert main.analysis_visits_requested == 500

        engine.terminate_queries()
        assert main.analysis_visits_requested == 0

        game.set_current_node(main)
        assert main.analysis_visits_requested == 500
        writer, messages = self.start_writer(engine)
        try:
            sent = [messages.get(timeout=5) for _ in range(2)]
        finally:
            self.stop_writer(engine, writer)
        assert sent[0]["priority"] == 1000
        assert sent[0]["maxVisits"] == 500
        assert sent[0]["analyzeTurns"] == [1]


class FakeNode:
    """Just the bits of GameNode that the AI wait loops read."""

    def __init__(self):
        self.analysis_complete = False
        self.player = "B"
        self.next_player = "W"


class FakeGame:
    def __init__(self, katrain, engine, node):
        self.katrain = katrain
        self.engines = {"B": engine, "W": engine}
        self.current_node = node


class WaitingStrategy(AIStrategy):
    def generate_move(self):
        self.wait_for_analysis()
        return Move.from_gtp("D4", player="B"), "analysis arrived"


class TestDiscardedAnalysis:
    """A discarded query never calls back, so waiting on one has to end by itself."""

    def strategy(self, katrain):
        engine = StubEngine(katrain)
        return engine, WaitingStrategy(FakeGame(katrain, engine, FakeNode()), {})

    def test_wait_for_analysis_aborts_after_new_game(self, katrain):
        engine, strategy = self.strategy(katrain)
        engine.on_new_game()  # bumps query_generation, discarding outstanding work
        with pytest.raises(AnalysisDiscardedException):
            strategy.wait_for_analysis()

    def test_wait_for_analysis_aborts_after_restart(self, katrain):
        engine, strategy = self.strategy(katrain)
        engine.start = lambda: None
        engine.restart()
        with pytest.raises(AnalysisDiscardedException):
            strategy.wait_for_analysis()

    def test_wait_for_analysis_does_not_abort_while_the_query_still_stands(self, katrain):
        _engine, strategy = self.strategy(katrain)
        node = strategy.cn

        def complete_analysis():
            time.sleep(0.05)
            node.analysis_complete = True

        threading.Thread(target=complete_analysis, daemon=True).start()
        done = threading.Event()
        threading.Thread(target=lambda: (strategy.wait_for_analysis(), done.set()), daemon=True).start()
        assert done.wait(timeout=5), "wait_for_analysis did not return once the analysis completed"

    def test_generate_ai_move_gives_up_instead_of_raising(self, katrain, monkeypatch):
        """The discard lands while the move is being generated -- the interleaving that used to wedge."""
        engine, strategy = self.strategy(katrain)
        monkeypatch.setitem(STRATEGY_REGISTRY, "test:waiting", WaitingStrategy)

        result = []
        done = threading.Event()
        threading.Thread(
            target=lambda: (result.append(generate_ai_move(strategy.game, "test:waiting", {})), done.set()),
            daemon=True,
        ).start()
        time.sleep(0.05)  # let it reach the wait loop
        engine.on_new_game()

        assert done.wait(timeout=5), "generate_ai_move kept waiting for analysis that was discarded"
        assert [(None, None)] == result


@pytest.mark.parametrize("model", ["not-configured", "missing", "installed", "custom"])
def test_human_model_tracks_the_local_engine_command(katrain, monkeypatch, tmp_path, model):
    monkeypatch.setattr(KataGoEngine, "get_engine_path", lambda *_: "katago")
    monkeypatch.setattr(KataGoEngine, "start", lambda *_: None)
    config = {"model": "main-model", "config": "katago.cfg"}
    path = tmp_path / "human.bin.gz"
    if model != "not-configured":
        config["humanlike_model"] = str(path)
    if model == "installed":
        path.write_bytes(b"sample")
    if model == "custom":
        config.update(backend="custom", altcommand="custom-analysis-command")

    engine = KataGoEngine(katrain, config)

    assert engine.human_model_configured is {"installed": True, "custom": None}.get(model, False)
    assert ("-human-model" in engine.command) == (model == "installed")
