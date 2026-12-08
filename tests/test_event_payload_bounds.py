from tracefix.runtime.contracts import Phase, RunState
from tracefix.storage.artifacts import MAX_EVENT_STRING_CHARS, bound_event_payload
from tracefix.storage.store import MemoryStore


def state_for():
    return RunState(run_id='run-event-bound', scope_id='bound', goal='事件体积边界',
                    url='http://localhost', mode='repair', phase=Phase.DIAGNOSE)


def test_oversized_event_strings_are_truncated_with_original_length():
    store, state = MemoryStore(), state_for()
    traceback_text = 'x' * (MAX_EVENT_STRING_CHARS * 4)
    event = store.event(state, 'run.error', {'error': 'boom', 'error_details': {'exception_traceback': traceback_text}})
    stored = event['payload']['error_details']['exception_traceback']
    assert len(stored) < len(traceback_text)
    assert stored.startswith('x' * MAX_EVENT_STRING_CHARS)
    assert str(len(traceback_text)) in stored
    assert event['payload']['error'] == 'boom'


def test_ordinary_payload_is_unchanged_and_still_redacted():
    store, state = MemoryStore(), state_for()
    payload = {'operation_id': 'op-1', 'items': ['a', 'b'], 'count': 3, 'api_key': 'secret-value'}
    event = store.event(state, 'tool.completed', payload)
    assert event['payload'] == {'operation_id': 'op-1', 'items': ['a', 'b'], 'count': 3, 'api_key': '[REDACTED]'}


def test_bound_event_payload_keeps_strings_at_limit():
    exact = 'y' * MAX_EVENT_STRING_CHARS
    assert bound_event_payload({'nested': [exact]}) == {'nested': [exact]}
