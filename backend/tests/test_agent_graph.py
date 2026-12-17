import pytest
from langchain_core.messages import AIMessage

pytest.importorskip("langchain_openai")
from app.agent.graph import build_dm_graph


class FakeModel:
    def __init__(self):
        self.calls = 0

    def bind_tools(self, tools):
        return self

    def invoke(self, messages):
        self.calls += 1
        if self.calls == 1:
            return AIMessage(
                content="",
                tool_calls=[
                    {
                        "name": "get_game_state",
                        "args": {},
                        "id": "call-1",
                        "type": "tool_call",
                    }
                ],
            )
        return AIMessage(content="当前房间仍在搜证阶段。")


def test_agent_runs_tool_then_renders_model_response(monkeypatch):
    fake_model = FakeModel()
    monkeypatch.setattr(
        "app.agent.graph.get_deepseek_config",
        lambda: {
            "api_key": "test-key",
            "base_url": "https://example.invalid",
            "model": "test-model",
        },
    )
    monkeypatch.setattr(
        "app.agent.graph.ChatOpenAI",
        lambda **kwargs: fake_model,
    )

    from langchain_core.tools import tool

    @tool
    def get_game_state() -> dict:
        """Return a deterministic game state for the test."""
        return {
            "status": "success",
            "visibility": "private",
            "message": None,
            "clue_ids": [],
            "data": {"stage_id": "investigation"},
        }

    graph = build_dm_graph(checkpointer=None, tools=[get_game_state])
    result = graph.invoke(
        {
            "room_id": "ROOM1",
            "player_id": "PLAYER1",
            "request_type": "player_private",
            "player_message": "现在是什么阶段？",
            "context": {
                "DM_SYSTEM": "只回答测试问题。",
                "GAME_STATE": {"stage_id": "investigation"},
            },
        }
    )

    assert result["response"] == "当前房间仍在搜证阶段。"
    assert result["visibility"] == "private"
    assert fake_model.calls == 2
    assert result["tool_name"] == "get_game_state"
    assert result["tool_status"] == "success"


@pytest.mark.parametrize("expired", [True, False])
def test_private_tool_deadline_and_render_failure(monkeypatch, expired):
    from unittest.mock import Mock
    from app.agent.tools import build_dm_tools
    from langgraph.checkpoint.memory import InMemorySaver

    model = Mock()
    model.bind_tools.return_value = model
    model.invoke.side_effect = [
        AIMessage(
            content="",
            tool_calls=[
                {
                    "name": "inspect_object",
                    "args": {"location_id": "hall", "object_text": "desk"},
                    "id": "call-1",
                    "type": "tool_call",
                }
            ],
        ),
        TimeoutError("provider timeout"),
        AIMessage(content="第二次回复"),
    ]
    monkeypatch.setattr(
        "app.agent.graph.get_deepseek_config",
        lambda: {
            "api_key": "test-key",
            "base_url": "https://example.invalid",
            "model": "test-model",
        },
    )
    monkeypatch.setattr("app.agent.graph.ChatOpenAI", lambda **kwargs: model)
    repo, search, ids = Mock(), Mock(), Mock()
    game = {"stage_id": "investigation", "stage_started_at": "now"}
    repo.get.return_value = {"game": game}
    ids.execute.side_effect = lambda key, run: run()
    search.inspect_object.return_value = {"message": "找到了信件。", "clue_id": "clue_01"}
    tools = build_dm_tools(repo, search, Mock(), ids)
    graph = build_dm_graph(checkpointer=InMemorySaver(), tools=tools)
    request = {
        "room_id": "R",
        "player_id": "A",
        "request_type": "player_private",
        "context": {"GAME_STATE": game},
        "player_message": "查看书桌",
        "tool_deadline": 0 if expired else None,
    }
    config = {"configurable": {"thread_id": "player:1"}}
    if expired:
        with pytest.raises(TimeoutError):
            graph.invoke(request, config=config)
        search.inspect_object.assert_not_called()
        return
    first = graph.invoke(request, config=config)
    assert first["response"] == "找到了信件。"
    assert first["clue_ids"] == ["clue_01"]
    second = graph.invoke({**request, "player_message": "再问一次"}, config=config)
    assert second["response"] == "第二次回复"
    assert second["clue_ids"] == [] and not second["tool_used"]
    questions = [m.content for m in second["messages"] if m.type == "human"]
    assert len(questions) == 2 and "再问一次" in questions[-1]
    search.inspect_object.assert_called_once()
