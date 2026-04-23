"""
Hook wrapper "result" utilities.
"""

from __future__ import annotations

import time
from collections.abc import Callable
from types import TracebackType
from typing import cast
from typing import final
from typing import Generic
from typing import TypeAlias
from typing import TypeVar


_ExcInfo: TypeAlias = tuple[type[BaseException], BaseException, TracebackType | None]
ResultType = TypeVar("ResultType")


class HookCallError(Exception):
    """Hook was called incorrectly."""


@final
class Result(Generic[ResultType]):
    """An object used to inspect and set the result in a :ref:`hook wrapper
    <hookwrappers>`."""

    __slots__ = ("_result", "_exception", "_traceback", "_hook_name", "_created_at")

    def __init__(
        self,
        result: ResultType | None,
        exception: BaseException | None,
        hook_name: str | None = None,
    ) -> None:
        """:meta private:"""
        self._result = result
        self._exception = exception
        # Exception __traceback__ is mutable, this keeps the original.
        self._traceback = exception.__traceback__ if exception is not None else None
        #: The name of the hook that produced this result, if available.
        self._hook_name = hook_name
        self._created_at = time.monotonic()

    @property
    def hook_name(self) -> str | None:
        """The name of the hook call that produced this result, or ``None``
        if not available.

        .. versionadded:: 1.6.0
        """
        return self._hook_name

    @property
    def created_at(self) -> float:
        """Monotonic timestamp of when this result was created.

        .. versionadded:: 1.6.0
        """
        return self._created_at

    @property
    def excinfo(self) -> _ExcInfo | None:
        """:meta private:"""
        exc = self._exception
        if exc is None:
            return None
        else:
            return (type(exc), exc, self._traceback)

    @property
    def exception(self) -> BaseException | None:
        """:meta private:"""
        return self._exception

    @property
    def exception_chain(self) -> list[BaseException]:
        """Return the chain of exceptions linked via ``__cause__``.

        When exceptions propagate through multiple hook wrappers, each
        wrapper's failure is chained via ``__cause__``. This property
        returns the full chain as a list, from the most recent exception
        to the original cause.

        Returns an empty list if there is no exception.

        .. versionadded:: 1.6.0
        """
        chain: list[BaseException] = []
        exc = self._exception
        seen: set[int] = set()
        while exc is not None and id(exc) not in seen:
            chain.append(exc)
            seen.add(id(exc))
            exc = exc.__cause__
        return chain

    @classmethod
    def from_call(
        cls,
        func: Callable[[], ResultType],
        hook_name: str | None = None,
    ) -> Result[ResultType]:
        """:meta private:"""
        __tracebackhide__ = True
        result = exception = None
        try:
            result = func()
        except BaseException as exc:
            exception = exc
        return cls(result, exception, hook_name=hook_name)

    def force_result(self, result: ResultType) -> None:
        """Force the result(s) to ``result``.

        If the hook was marked as a ``firstresult`` a single value should
        be set, otherwise set a (modified) list of results. Any exceptions
        found during invocation will be deleted.

        This overrides any previous result or exception.
        """
        self._result = result
        self._exception = None
        self._traceback = None

    def force_exception(self, exception: BaseException) -> None:
        """Force the result to fail with ``exception``.

        This overrides any previous result or exception.

        .. versionadded:: 1.1.0
        """
        self._result = None
        self._exception = exception
        self._traceback = exception.__traceback__ if exception is not None else None

    def get_result(self) -> ResultType:
        """Get the result(s) for this hook call.

        If the hook was marked as a ``firstresult`` only a single value
        will be returned, otherwise a list of results.
        """
        __tracebackhide__ = True
        exc = self._exception
        tb = self._traceback
        if exc is None:
            return cast(ResultType, self._result)
        else:
            raise exc.with_traceback(tb)


# Historical name (pluggy<=1.2), kept for backward compatibility.
_Result = Result
