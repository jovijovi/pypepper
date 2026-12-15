"""Chained context implementation."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from pypepper.common.context.interfaces import IContext
from pypepper.common.utils import uuid
from pypepper.errors import ERROR_CONTEXT_INDEX_NOT_FOUND
from pypepper.exceptions import InternalException


class Context(IContext):
    """
    Context
    """

    def __init__(
        self,
        context_id: str | None = None,
        parent: IContext | None = None,
    ) -> None:
        self.index: int = 0
        self.context_id: str | None = context_id
        self.context: dict[Any, Any] = {}
        self.parent: IContext | None = parent

        if parent is not None:
            self.index = parent.index + 1

    def with_value(self, key: Any, value: Any) -> IContext:
        """
        Set context key/value
        :param key: key
        :param value: value
        :return: Context
        """

        self.context[key] = value
        return self

    def trace(self, index: int) -> IContext:
        """
        Trace to the context by index iteratively.
        :param index: context index.
        :return: Context.
        :raises InternalException: if the index is not present in the chain
        """

        if index < 0 or index > self.index:
            raise InternalException(ERROR_CONTEXT_INDEX_NOT_FOUND)

        cursor: IContext | None = self
        while cursor is not None:
            if cursor.index == index:
                return cursor
            cursor = cursor.parent
        raise InternalException(ERROR_CONTEXT_INDEX_NOT_FOUND)

    def length(self) -> int:
        """
        Get the length from the context with index 0 to the current context
        :return: length
        """

        return self.index + 1

    def head(self) -> IContext:
        """
        Get context chain head
        :return: context chain head
        """

        return self.trace(0)


def new(
    context_id: str | None = None,
    parent: Context | None = None,
) -> Context:
    """
    New context.
    :param context_id: new context ID (optional).
    :param parent: the parent context (optional).
    :return: context.
    """

    return Context(
        context_id=context_id,
        parent=parent,
    )


def born(
    length: int,
    parent: Context | None = None,
    id_provider: Callable[[], Any] | None = None,
) -> Context:
    """
    Born the context chain iteratively.
    :param length: chain length.
    :param parent: parent context.
    :param id_provider: context ID provider.
    :return: context.
    """

    if length < 1:
        raise ValueError(f"born length must be >= 1, got {length}")

    def _next_id() -> str:
        raw = id_provider() if id_provider is not None else uuid.new_uuid()
        return str(raw)

    current = parent
    if current is None:
        current = new(context_id=_next_id())
    elif current.index > length - 1:
        raise ValueError(f"parent index {current.index} exceeds target length {length}")

    while current.index < length - 1:
        current = new(parent=current, context_id=_next_id())
    return current
