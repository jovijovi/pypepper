"""Event-triggered finite state machine with rollback."""

from __future__ import annotations

from collections.abc import Callable, Collection, MutableMapping
from typing import Any

from pypepper.errors import ERROR_INVALID_EVENT
from pypepper.event.interfaces import IEvent
from pypepper.exceptions import InternalException
from pypepper.fsm.interfaces import IFSM, IOptions, IResponse, IState, ITarget, ITransition


class State(IState):
    """
    Machine State
    """

    def __init__(self, value: str) -> None:
        self.value = value

    def __eq__(self, other: object) -> bool:
        if isinstance(other, IState):
            return self.value == other.value
        return NotImplemented

    def __hash__(self) -> int:
        return hash((IState, self.value))

    def __repr__(self) -> str:
        return f"State({self.value!r})"


class Transition(ITransition):
    """
    State Transition
    """

    def __init__(
        self,
        event: IEvent,
        from_state: Collection[IState],
        to_state: IState,
        handler: Callable[..., Any] | None = None,
        context: MutableMapping[Any, Any] | None = None,
    ) -> None:
        self.event = event
        self.from_state = from_state
        self.to_state = to_state
        self.handler = handler
        self.context = context


class Options(IOptions):
    """
    FSM Options
    """

    def __init__(
        self,
        fsm_id: str,
        initial: IState,
        transitions: Collection[ITransition],
    ) -> None:
        self.fsm_id = fsm_id
        self.initial = initial
        self.transitions = transitions


class Target(ITarget):
    """
    Target state with handler
    """

    def __init__(
        self,
        state: IState,
        handler: Callable[..., Any] | None = None,
        context: MutableMapping[Any, Any] | None = None,
    ) -> None:
        self.state = state
        self.handler = handler
        self.context = context


class Response(IResponse):
    """
    Transition response
    """

    def __init__(
        self,
        state: IState,
        error: Any,
        event_handler_result: Any | None = None,
        transition_result: Any | None = None,
    ) -> None:
        self.state = state
        self.error = error
        self.event_handler_result = event_handler_result
        self.transition_result = transition_result


class FSM(IFSM):
    """
    Finite State Machine
    """

    def __init__(self, options: IOptions) -> None:
        self._id = options.fsm_id
        self._current: IState | None = options.initial
        self._transitions: MutableMapping[tuple[str, str, str], ITarget] = {}
        self._events: MutableMapping[tuple[str, str], IEvent] = {}
        self._states: MutableMapping[IState, bool] = {}

        for tr in options.transitions:
            for from_state in tr.from_state:
                self._transitions[self._build_transition_key(tr.event, from_state)] = Target(
                    state=tr.to_state,
                    handler=tr.handler,
                    context=tr.context,
                )
                self._states[from_state] = True
            self._states[tr.to_state] = True
            self._events[self._build_event_key(tr.event)] = tr.event

    @staticmethod
    def _build_transition_key(event: IEvent, from_state: IState) -> tuple[str, str, str]:
        """Build an immutable tuple key for transition lookup."""
        return (event.data.flow, event.data.name, from_state.value)

    @staticmethod
    def _build_event_key(event: IEvent) -> tuple[str, str]:
        """Build an immutable tuple key for registered events."""
        return (event.data.flow, event.data.name)

    def _run_handler_with_rollback(
        self,
        prev: IState,
        fn: Callable[..., Any],
        ctx: Any | None,
        *,
        event_handler_result: Any | None = None,
    ) -> tuple[Any | None, Response | None]:
        """Execute a handler, rolling back ``_current`` on any exception or BaseException."""
        try:
            result = fn(ctx) if ctx is not None else fn()
            return result, None
        except Exception as e:
            self._current = prev
            return None, Response(
                state=self._current,
                error=e,
                event_handler_result=event_handler_result,
            )
        except BaseException:
            self._current = prev
            raise

    def _transition(
        self,
        event: IEvent,
        handler: Callable[..., Any] | None = None,
        context: MutableMapping[Any, Any] | None = None,
    ) -> Response:
        """
        Transition state
        :param event: event
        :param handler: transition handler
        :param context: transition handler's context
        :return: transition response
        """

        if self._current is None:
            raise InternalException(ERROR_INVALID_EVENT)

        key = self._build_transition_key(event, self._current)

        target = self._transitions.get(key)
        if not target:
            return Response(
                state=self._current,
                error=InternalException(ERROR_INVALID_EVENT),
            )

        prev = self._current
        self._current = target.state

        event_handler_result: Any | None = None
        if target.handler:
            event_handler_result, err_resp = self._run_handler_with_rollback(prev, target.handler, target.context)
            if err_resp is not None:
                return err_resp

        transition_result: Any | None = None
        if handler:
            transition_result, err_resp = self._run_handler_with_rollback(
                prev,
                handler,
                context,
                event_handler_result=event_handler_result,
            )
            if err_resp is not None:
                return err_resp

        return Response(
            state=self._current,
            error=None,
            event_handler_result=event_handler_result,
            transition_result=transition_result,
        )

    def current(self) -> IState | None:
        """
        Get FSM current state.
        :return: current state (None after close)
        """

        return self._current

    def restore(self, state: IState | None) -> None:
        """Restore current state without running a transition (rollback helper)."""
        self._current = state

    def on(
        self,
        event: IEvent,
        handler: Callable[..., Any] | None = None,
        context: MutableMapping[Any, Any] | None = None,
    ) -> IResponse:
        """
        Trigger event
        :param event: event
        :param handler: transition handler
        :param context: transition handler's context
        :return: transition response
        """

        return self._transition(event, handler, context)

    def close(self) -> None:
        """
        Close FSM (unsafe)
        :return: None
        """

        self._transitions.clear()
        self._events.clear()
        self._states.clear()
        self._current = None


def new(options: IOptions) -> FSM:
    """
    New an FSM.
    :param options: FSM options.
    :return: instance of FSM.
    """

    return FSM(options)
