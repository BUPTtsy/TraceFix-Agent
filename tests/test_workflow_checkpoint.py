from typing import TypedDict

import pytest
from langgraph.graph import START, StateGraph
from langgraph.types import interrupt

from tracefix.runtime.smoke import make_engine
from tracefix.runtime.workflow_checkpoint import WORKFLOW_VERSION, require_compatible_checkpoint


class LegacyState(TypedDict):
    data: dict
    next_node: str


async def test_legacy_checkpoint_is_preserved_and_rejected_before_execution(tmp_path):
    engine, state = make_engine(tmp_path)
    engine.store.save(state)
    builder = StateGraph(LegacyState)

    def pause_legacy(payload):
        interrupt('旧版暂停')
        return payload

    builder.add_node('paused', pause_legacy)
    builder.add_edge(START, 'paused')
    graph = builder.compile(checkpointer=engine.graph.checkpointer)
    config = {'configurable': {'thread_id': state.run_id}}
    await graph.ainvoke(engine.output(state, 'paused'), config)
    before = await graph.aget_state(config)
    events = engine.store.trace(state.run_id, state.scope_id)
    with pytest.raises(RuntimeError, match='检查点.*不兼容|检查点.*旧版'):
        await engine.run(state)
    after = await graph.aget_state(config)
    assert after.values == before.values
    assert after.next == before.next == ('paused',)
    assert engine.store.trace(state.run_id, state.scope_id) == events


async def test_new_thread_accepts_current_version_checkpoint(tmp_path):
    engine, state = make_engine(tmp_path)
    config = {'configurable': {'thread_id': state.run_id}}
    await require_compatible_checkpoint(engine.graph, config)
    await engine.graph.aupdate_state(config, {
        **engine.output(state, 'prelude'), 'workflow_version': WORKFLOW_VERSION})
    await require_compatible_checkpoint(engine.graph, config)


async def test_unknown_future_workflow_version_is_rejected(tmp_path):
    engine, state = make_engine(tmp_path)
    config = {'configurable': {'thread_id': state.run_id}}
    await engine.graph.aupdate_state(config, {
        **engine.output(state, 'prelude'), 'workflow_version': WORKFLOW_VERSION + 1})
    with pytest.raises(RuntimeError, match='不兼容'):
        await require_compatible_checkpoint(engine.graph, config)
