"""ToolSpec.rereadable 为显式声明：只有确定性、可按工作区或冻结快照重读的工具才为真。"""
import pytest
from pydantic import BaseModel, ConfigDict

from tracefix.runtime.contracts import Phase, PatchProposal, digest
from tracefix.runtime.smoke import make_engine
from tracefix.tools.core import ToolSpec
from tracefix.tools.handlers import build_runtime_tools


class Query(BaseModel):
    model_config = ConfigDict(extra='forbid')
    query: str


def test_read_side_effect_alone_does_not_make_tool_rereadable():
    assert ToolSpec('web.lookup', '动态查询', Query, side_effect='read').rereadable is False
    assert ToolSpec('Read', '读取', Query, side_effect='read', rereadable=True).rereadable is True


@pytest.mark.parametrize('options', [
    {'side_effect': 'write', 'idempotency_key': digest},
    {'side_effect': 'external', 'idempotency_key': digest},
    {'side_effect': 'write', 'idempotency_key': digest, 'submission': True}])
def test_side_effect_tools_cannot_be_declared_rereadable(options):
    with pytest.raises(ValueError, match='可重读'):
        ToolSpec('x.write', '写入', Query, rereadable=True, **options)


def test_rereadable_flag_must_be_boolean():
    with pytest.raises(ValueError, match='可重读'):
        ToolSpec('Read', '读取', Query, rereadable='yes')


def test_runtime_registers_only_deterministic_readers_as_rereadable(tmp_path):
    engine, state = make_engine(tmp_path / 'run')
    state.phase = Phase.DIAGNOSE
    registry = build_runtime_tools(engine, state, PatchProposal).registry
    flags = {spec.name: spec.rereadable for spec in registry.specs}
    for name in ('Read', 'Grep', 'Glob', 'code.analyze', 'context.expand'):
        assert flags[name] is True, name
    dynamic = [name for name in ('memory.search', 'WebSearch', 'TaskGet', 'rules.get') if name in flags]
    assert dynamic and not any(flags[name] for name in dynamic)
