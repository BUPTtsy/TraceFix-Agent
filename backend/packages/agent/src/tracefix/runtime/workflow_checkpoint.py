WORKFLOW_VERSION = 2


async def require_compatible_checkpoint(graph, config):
    if not getattr(graph, 'checkpointer', None):
        return
    snapshot = await graph.aget_state(config)
    if not snapshot.values or 'data' not in snapshot.values:
        return
    version = snapshot.values.get('workflow_version')
    if version != WORKFLOW_VERSION:
        raise RuntimeError(
            '当前检查点属于旧版或不兼容的流程图，不能直接恢复到八节点流程。'
            '原检查点与产物已保留，请使用匹配版本恢复，或显式创建新的 Run。')
