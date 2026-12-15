from pypepper.scheduler import events
from pypepper.scheduler.channel import manager
from pypepper.scheduler.events import FSM
from pypepper.scheduler.job import Job
from pypepper.scheduler.status import Status


def test_scheduler():
    jobs: list[Job] = []
    for _i in range(10):
        job = Job("Foo")
        job.channel_id = "bar"
        job.scheduled()
        jobs.append(job)

    chan = manager.get("bar")
    assert chan is not None
    assert chan.length() == 10
    for job in jobs:
        assert job.status == Status.SCHEDULED.value
        saved = Job.get_saved(job.id)
        assert saved is not None
        assert saved.status == Status.SCHEDULED.value


def test_status():
    machine = FSM()

    status1 = machine.on(events.INIT)
    assert status1.error is None
    assert status1.state.value == Status.INITIALIZING

    dup_init = machine.on(events.INIT)
    assert dup_init.error is not None
    assert dup_init.state.value == Status.INITIALIZING

    status2 = machine.on(events.SCHEDULE)
    assert status2.error is None
    assert status2.state.value == Status.SCHEDULED

    status3 = machine.on(events.RUN)
    assert status3.error is None
    assert status3.state.value == Status.IN_PROGRESS

    status4 = machine.on(events.COMPLETE)
    assert status4.error is None
    assert status4.state.value == Status.COMPLETED

    bad_fail = machine.on(events.FAIL)
    assert bad_fail.error is not None
    assert bad_fail.state.value == Status.COMPLETED


if __name__ == "__main__":
    import pytest

    pytest.main()
