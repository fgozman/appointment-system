"""The conversation graph (SPEC 12.1), checkpointed per session thread.

```
start / quick reply / field answer → booking_actions
free text → understand_message → resolve_and_match → route_by_intent
    question → answer_question;  otherwise → booking_actions
→ write_reply → END (the session service sends the texts)
```
Nodes are plain `(state, deps)` functions; `Deps` reaches them as the run's context.
"""

from typing import Any, Literal

from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph.graph import END, START, StateGraph
from langgraph.graph.state import CompiledStateGraph
from langgraph.runtime import Runtime

from appointments.conversation.deps import Deps
from appointments.conversation.nodes.answer import answer_question
from appointments.conversation.nodes.booking import booking_actions
from appointments.conversation.nodes.reply import write_reply
from appointments.conversation.nodes.resolve import resolve_and_match
from appointments.conversation.nodes.understand import understand_message
from appointments.conversation.state import State

Graph = CompiledStateGraph[State, Deps, State, State]


async def _understand(state: State, runtime: Runtime[Deps]) -> dict[str, Any]:
    return await understand_message(state, runtime.context.models)


async def _resolve(state: State, runtime: Runtime[Deps]) -> dict[str, Any]:
    return await resolve_and_match(state, runtime.context)


async def _booking(state: State, runtime: Runtime[Deps]) -> dict[str, Any]:
    return await booking_actions(state, runtime.context)


async def _answer(state: State, runtime: Runtime[Deps]) -> dict[str, Any]:
    return await answer_question(state, runtime.context)


async def _reply(state: State) -> dict[str, Any]:
    return await write_reply(state)


def route_input(state: State) -> Literal["booking_actions", "understand_message"]:
    """Greetings, quick replies and answers to a field question need no model."""
    if state.get("event") or state.get("quick_reply") or state.get("step") == "ask_field":
        return "booking_actions"
    return "understand_message"


def route_by_intent(state: State) -> Literal["answer_question", "booking_actions"]:
    understanding = state.get("understanding") or {}
    if understanding.get("intent") == "question":
        return "answer_question"
    return "booking_actions"


def build_graph(checkpointer: BaseCheckpointSaver[Any]) -> Graph:
    graph = StateGraph(State, context_schema=Deps)
    graph.add_node("understand_message", _understand)
    graph.add_node("resolve_and_match", _resolve)
    graph.add_node("booking_actions", _booking)
    graph.add_node("answer_question", _answer)
    graph.add_node("write_reply", _reply)
    graph.add_conditional_edges(START, route_input)
    graph.add_edge("understand_message", "resolve_and_match")
    graph.add_conditional_edges("resolve_and_match", route_by_intent)
    graph.add_edge("booking_actions", "write_reply")
    graph.add_edge("answer_question", "write_reply")
    graph.add_edge("write_reply", END)
    return graph.compile(checkpointer=checkpointer)
