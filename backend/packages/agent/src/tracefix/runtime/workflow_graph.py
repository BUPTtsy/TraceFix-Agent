from __future__ import annotations

from typing import NotRequired, TypedDict

from langgraph.graph import END, START, StateGraph

from tracefix.runtime.node_executor import node_callable


class GraphState(TypedDict):
    data: dict
    next_node: str
    workflow_version: NotRequired[int]


STAGE_STEPS = {
    'prepare': ('prepare',),
    'plan': ('harness_initialize',),
    'investigate': ('harness_claim', 'prepare', 'decide', 'execute', 'explore_gate', 'reproduce', 'check_suite'),
    'implement': ('harness_code', 'patch'),
    'verify': ('verify', 'check_suite', 'harness_review'),
    'accept': ('close_increment', 'harness_accept'),
    'final_acceptance': ('harness_final',),
    'finalize': ('finalize', 'harness_finalize'),
}
STEP_STAGES = {step: stage for stage, steps in STAGE_STEPS.items() for step in steps}
CONTROL_STEPS = ('prelude', 'paused')


def phase_target(state):
    phase = state.get('phase', 'PREPARE')
    if (phase == 'FINALIZE' and state.get('harness_job_id')
            and state.get('harness_stage') == 'handoff' and state.get('outcome') == 'FIX_VERIFIED'):
        return 'close_increment'
    if state.get('harness_job_id') and state.get('harness_stage') == 'initialize' and phase != 'PREPARE':
        return 'harness_initialize'
    if phase != 'FINALIZE' and state.get('check_suite_stage') and not state.get('check_suite_completed'):
        return 'check_suite'
    return {'PREPARE': 'prepare', 'EXPLORE': 'decide', 'REPRODUCE': 'reproduce',
        'DIAGNOSE': 'harness_code', 'PATCH': 'patch', 'VERIFY': 'verify',
        'REVIEW': 'harness_review', 'FINALIZE': 'finalize'}[phase]


def stage_for(payload):
    target = payload['next_node']
    state = payload['data']
    if target == 'end':
        return 'end'
    if target in CONTROL_STEPS:
        target = phase_target(state)
    if target == 'prepare':
        return 'investigate' if state.get('harness_task_id') else 'prepare'
    if target == 'check_suite':
        return 'verify' if state.get('check_suite_stage') == 'verify' else 'investigate'
    if target not in STEP_STAGES:
        raise ValueError('未知工作流步骤：' + target)
    return STEP_STAGES[target]


def stage_destination(stage):
    def destination(payload):
        target = payload['next_node']
        if target in CONTROL_STEPS:
            return target
        return target if stage_for(payload) == stage else 'end'

    return destination


def build_stage(engine, stage):
    graph = StateGraph(GraphState)
    steps = (*STAGE_STEPS[stage], *CONTROL_STEPS)
    destination = stage_destination(stage)
    targets = {step: step for step in steps} | {'end': END}
    for step in steps:
        graph.add_node(step, node_callable(engine, step))
        graph.add_conditional_edges(step, destination, targets)
    graph.add_conditional_edges(START, destination, targets)
    return graph.compile(name=stage)


def build_workflow(engine, saver):
    graph = StateGraph(GraphState)
    targets = {stage: stage for stage in STAGE_STEPS} | {'end': END}
    for stage in STAGE_STEPS:
        graph.add_node(stage, build_stage(engine, stage))
        graph.add_conditional_edges(stage, stage_for, targets)
    graph.add_conditional_edges(START, stage_for, targets)
    return graph.compile(checkpointer=saver, name='tracefix_workflow')
