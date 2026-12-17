import os
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from pysgf import Move

from katrain.core.ai import ai_rank_estimation, generate_ai_move
from katrain.core.base_katrain import KaTrainBase
from katrain.core.constants import (
    AI_HUMAN,
    AI_PRO,
    AI_STRATEGIES,
    AI_STRATEGIES_RECOMMENDED_ORDER,
    OUTPUT_ERROR,
    OUTPUT_INFO,
)
from katrain.core.engine import KataGoEngine
from katrain.core.game import Game
from katrain.core.lang import i18n


class TestAI:
    def test_order(self):
        assert set(AI_STRATEGIES_RECOMMENDED_ORDER) == set(AI_STRATEGIES)

    @pytest.mark.skipif(os.environ.get("CI", "").lower() == "true", reason="GH actions has no OpenCL")
    def test_ai_strategies(self):
        katrain = KaTrainBase(force_package_config=True, debug_level=0)
        engine = KataGoEngine(katrain, katrain.config("engine"))

        game = Game(katrain, engine)
        n_rounds = 3
        for _ in range(n_rounds):
            for strategy in AI_STRATEGIES:
                if strategy in [AI_HUMAN, AI_PRO]:
                    continue
                settings = katrain.config(f"ai/{strategy}")
                move, played_node = generate_ai_move(game, strategy, settings)
                katrain.log(f"Testing strategy {strategy} -> {move}", OUTPUT_INFO)
                assert move.coords is not None
                assert played_node == game.current_node

        assert game.current_node.depth == (len(AI_STRATEGIES) - 2) * n_rounds

        for strategy in AI_STRATEGIES:
            if strategy in [AI_HUMAN, AI_PRO]:
                continue
            game = Game(katrain, engine)
            settings = katrain.config(f"ai/{strategy}")
            move, played_node = generate_ai_move(game, strategy, settings)
            katrain.log(f"Testing strategy on first move {strategy} -> {move}", OUTPUT_INFO)
            assert game.current_node.depth == 1

    def test_ai_rank_estimation(self):
        katrain = KaTrainBase(force_package_config=True, debug_level=0)
        for strategy in AI_STRATEGIES:
            if strategy in [AI_HUMAN, AI_PRO]:
                continue
            settings = katrain.config(f"ai/{strategy}")
            rank = ai_rank_estimation(strategy, settings)
            assert -20 <= rank <= 9


@pytest.mark.parametrize("strategy", [AI_HUMAN, AI_PRO])
@pytest.mark.parametrize(
    "failure", ["missing_local_model", "query_error", "empty_result", "missing_policy", "empty_policy", "zero_policy"]
)
def test_human_style_does_not_play_a_fallback_move(strategy, failure):
    controller = KaTrainBase(force_package_config=True, debug_level=0)
    controller.log = Mock()
    engine = Mock(query_generation=0, human_model_configured=False if failure == "missing_local_model" else None)
    # A strong default-policy move is available, but must never be played as human-style.
    node = SimpleNamespace(player="W", next_player="B", policy_ranking=[(1.0, Move((0, 0), player="B"))])
    game = SimpleNamespace(
        katrain=controller, current_node=node, engines={"W": engine}, board_size=(19, 19), play=Mock()
    )
    if failure == "query_error":
        engine.request_analysis.side_effect = lambda *_, **kw: kw["error_callback"]({"error": "no Human SL"})
    else:
        analysis = {
            "empty_result": {},
            "missing_policy": {"moveInfos": []},
            "empty_policy": {"humanPolicy": []},
            "zero_policy": {"humanPolicy": [0.0] * 362},
        }.get(failure, {"humanPolicy": []})
        engine.request_analysis.side_effect = lambda *_, **kw: kw["callback"](analysis, False)

    assert generate_ai_move(game, strategy, controller.config(f"ai/{strategy}")) == (None, None)
    game.play.assert_not_called()
    if failure == "missing_local_model":
        engine.request_analysis.assert_not_called()
        controller.log.assert_any_call(i18n._("human model required"), OUTPUT_ERROR)
    else:
        engine.request_analysis.assert_called_once()
        controller.log.assert_any_call(i18n._("human model no policy"), OUTPUT_ERROR)


def test_human_style_works_when_remote_engine_supplies_policy():
    controller = KaTrainBase(force_package_config=True, debug_level=0)
    engine = Mock(query_generation=0, human_model_configured=None)
    node = SimpleNamespace(player="W", next_player="B")
    played = SimpleNamespace()
    game = SimpleNamespace(
        katrain=controller,
        current_node=node,
        engines={"W": engine},
        board_size=(19, 19),
        play=Mock(return_value=played),
    )
    engine.request_analysis.side_effect = lambda *_, **kw: kw["callback"]({"humanPolicy": [1.0] + [0.0] * 361}, False)

    move, result = generate_ai_move(game, AI_HUMAN, controller.config(f"ai/{AI_HUMAN}"))
    assert (move.coords, result) == ((0, 18), played)
    game.play.assert_called_once_with(move, expected_node=node)
