from pypepper.event import event
from pypepper.fsm import fsm


def test_handler_failure_rolls_back_state():
    evt = event.new()
    evt.set_name("OpenDoor")
    evt.set_src("Closed")

    def boom():
        raise Exception("handler failed")

    machine = fsm.new(
        fsm.Options(
            fsm_id="rollback-test",
            initial=fsm.State("Closed"),
            transitions=[
                fsm.Transition(
                    event=evt,
                    from_state=[fsm.State("Closed")],
                    to_state=fsm.State("Opened"),
                    handler=boom,
                )
            ],
        )
    )

    assert machine.current().value == "Closed"
    rsp = machine.on(evt)
    assert str(rsp.error) == "handler failed"
    assert rsp.state.value == "Closed"
    assert machine.current().value == "Closed"


def test_caller_handler_failure_rolls_back_state():
    evt = event.new()
    evt.set_name("OpenDoor")
    evt.set_src("Closed")

    machine = fsm.new(
        fsm.Options(
            fsm_id="rollback-caller",
            initial=fsm.State("Closed"),
            transitions=[
                fsm.Transition(
                    event=evt,
                    from_state=[fsm.State("Closed")],
                    to_state=fsm.State("Opened"),
                )
            ],
        )
    )

    rsp = machine.on(evt, handler=lambda: (_ for _ in ()).throw(Exception("caller failed")))
    assert str(rsp.error) == "caller failed"
    assert rsp.state.value == "Closed"
    assert machine.current().value == "Closed"


def test_state_equality_hashing_and_fsm_deduplication():
    assert fsm.State("Closed") == fsm.State("Closed")
    assert fsm.State("Closed") != fsm.State("Opened")
    assert fsm.State("Closed") != "Closed"
    assert len({fsm.State("A"), fsm.State("A"), fsm.State("B")}) == 2

    evt1 = event.new(name="Open")
    evt2 = event.new(name="Close")
    machine = fsm.new(
        fsm.Options(
            fsm_id="dedup-states",
            initial=fsm.State("Closed"),
            transitions=[
                fsm.Transition(event=evt1, from_state=[fsm.State("Closed")], to_state=fsm.State("Opened")),
                fsm.Transition(event=evt2, from_state=[fsm.State("Opened")], to_state=fsm.State("Closed")),
            ],
        )
    )
    assert len(machine._states) == 2
    assert fsm.State("Closed") in machine._states
    assert fsm.State("Opened") in machine._states


def test_base_exception_rolls_back_state_and_propagates():
    import asyncio

    import pytest

    evt = event.new(name="OpenDoor", src="Closed")

    def cancel_transition():
        raise asyncio.CancelledError("transition cancelled")

    machine1 = fsm.new(
        fsm.Options(
            fsm_id="cancel-transition",
            initial=fsm.State("Closed"),
            transitions=[
                fsm.Transition(
                    event=evt,
                    from_state=[fsm.State("Closed")],
                    to_state=fsm.State("Opened"),
                    handler=cancel_transition,
                )
            ],
        )
    )
    with pytest.raises(asyncio.CancelledError):
        machine1.on(evt)
    assert machine1.current().value == "Closed"

    machine2 = fsm.new(
        fsm.Options(
            fsm_id="cancel-caller",
            initial=fsm.State("Closed"),
            transitions=[
                fsm.Transition(
                    event=evt,
                    from_state=[fsm.State("Closed")],
                    to_state=fsm.State("Opened"),
                )
            ],
        )
    )

    def interrupt_caller():
        raise KeyboardInterrupt("aborted")

    with pytest.raises(KeyboardInterrupt):
        machine2.on(evt, handler=interrupt_caller)
    assert machine2.current().value == "Closed"
