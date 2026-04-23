"""
Call loop machinery
"""

from __future__ import annotations

from collections.abc import Generator
from collections.abc import Mapping
from collections.abc import Sequence
import threading
from typing import cast
from typing import final
from typing import NoReturn
from typing import TYPE_CHECKING
from typing import TypeAlias
import warnings

from ._hooks import HookImpl
from ._result import HookCallError
from ._result import Result
from ._warnings import PluggyTeardownRaisedWarning


# Need to distinguish between old- and new-style hook wrappers.
# Wrapping with a tuple is the fastest type-safe way I found to do it.
Teardown: TypeAlias = Generator[None, object, object]

# Thread-local storage for hook call context tracking.
_context_local = threading.local()


@final
class HookCallContext:
    """Context object for the currently executing hook call.

    Provides metadata about the active hook execution, including the hook
    name, call depth (for nested hook calls), and whether this is a
    firstresult call. Accessible via :func:`get_hook_call_context`.

    .. versionadded:: 1.6.0
    """

    __slots__ = ("hook_name", "depth", "firstresult", "caller_kwargs")

    def __init__(
        self,
        hook_name: str,
        depth: int,
        firstresult: bool,
        caller_kwargs: Mapping[str, object],
    ) -> None:
        #: Name of the hook being called.
        self.hook_name = hook_name
        #: Nesting depth of hook calls, starting from 1.
        self.depth = depth
        #: Whether this hook call returns only the first result.
        self.firstresult = firstresult
        #: The keyword arguments passed to the hook call.
        self.caller_kwargs = caller_kwargs

    def __repr__(self) -> str:
        return (
            f"<HookCallContext hook_name={self.hook_name!r} "
            f"depth={self.depth} firstresult={self.firstresult}>"
        )


def get_hook_call_context() -> HookCallContext | None:
    """Return the context of the currently executing hook call, or ``None``
    if not inside a hook call.

    This can be used by hook implementations to inspect metadata about the
    current hook execution, such as the hook name and nesting depth.

    .. versionadded:: 1.6.0
    """
    return getattr(_context_local, "current_context", None)


def run_old_style_hookwrapper(
    hook_impl: HookImpl, hook_name: str, args: Sequence[object]
) -> Teardown:
    """
    backward compatibility wrapper to run a old style hookwrapper as a wrapper
    """
    if TYPE_CHECKING:
        teardown = cast(Teardown, hook_impl.function(*args))
    else:
        teardown = hook_impl.function(*args)
    try:
        next(teardown)
    except StopIteration:
        _raise_wrapfail(teardown, "did not yield")
    try:
        res = yield
        result = Result(res, None, hook_name=hook_name)
    except BaseException as exc:
        result = Result(None, exc, hook_name=hook_name)
    try:
        teardown.send(result)
    except StopIteration:
        pass
    except BaseException as e:
        _warn_teardown_exception(hook_name, hook_impl, e)
        raise
    else:
        _raise_wrapfail(teardown, "has second yield")
    finally:
        teardown.close()
    return result.get_result()


def _raise_wrapfail(
    wrap_controller: Generator[None, object, object],
    msg: str,
) -> NoReturn:
    co = wrap_controller.gi_code  # type: ignore[attr-defined]
    raise RuntimeError(
        f"wrap_controller at {co.co_name!r} {co.co_filename}:{co.co_firstlineno} {msg}"
    )


def _warn_teardown_exception(
    hook_name: str, hook_impl: HookImpl, e: BaseException
) -> None:
    msg = (
        f"A plugin raised an exception during an old-style hookwrapper teardown.\n"
        f"Plugin: {hook_impl.plugin_name}, Hook: {hook_name}\n"
        f"{type(e).__name__}: {e}\n"
        f"For more information see https://pluggy.readthedocs.io/en/stable/api_reference.html#pluggy.PluggyTeardownRaisedWarning"  # noqa: E501
    )
    warnings.warn(PluggyTeardownRaisedWarning(msg), stacklevel=6)


def _multicall(
    hook_name: str,
    hook_impls: Sequence[HookImpl],
    caller_kwargs: Mapping[str, object],
    firstresult: bool,
) -> object | list[object]:
    """Execute a call into multiple python functions/methods and return the
    result(s).

    ``caller_kwargs`` comes from HookCaller.__call__().
    """
    __tracebackhide__ = True

    # Set up hook call context for depth tracking and introspection.
    parent_context = getattr(_context_local, "current_context", None)
    depth = (parent_context.depth + 1) if parent_context is not None else 1
    context = HookCallContext(hook_name, depth, firstresult, caller_kwargs)
    _context_local.current_context = context

    results: list[object] = []
    exception = None
    teardowns: list[Teardown] = []
    try:  # run impl and wrapper setup functions in a loop
        for hook_impl in reversed(hook_impls):
            try:
                args = [caller_kwargs[argname] for argname in hook_impl.argnames]
            except KeyError as e:
                raise HookCallError(
                    f"hook call must provide argument {e.args[0]!r}"
                ) from e

            if hook_impl.hookwrapper:
                function_gen = run_old_style_hookwrapper(hook_impl, hook_name, args)

                next(function_gen)  # first yield
                teardowns.append(function_gen)

            elif hook_impl.wrapper:
                res = hook_impl.function(*args)
                # If this cast is not valid, a type error is raised below,
                # which is the desired response.
                if TYPE_CHECKING:
                    function_gen = cast(Generator[None, object, object], res)
                else:
                    function_gen = res
                try:
                    next(function_gen)  # first yield
                except StopIteration:
                    _raise_wrapfail(function_gen, "did not yield")
                teardowns.append(function_gen)
            else:
                res = hook_impl.function(*args)
                if res is not None:
                    results.append(res)
                    if firstresult:  # halt further impl calls
                        break
    except BaseException as exc:
        exception = exc
    finally:
        if firstresult:  # first result hooks return a single value
            result = results[0] if results else None
        else:
            result = results

        # run all wrapper post-yield blocks
        for teardown in reversed(teardowns):
            try:
                if exception is not None:
                    try:
                        teardown.throw(exception)
                    except RuntimeError as re:
                        # StopIteration from generator causes RuntimeError
                        # even for coroutine usage - see #544
                        if (
                            isinstance(exception, StopIteration)
                            and re.__cause__ is exception
                        ):
                            teardown.close()
                            continue
                        else:
                            raise
                else:
                    teardown.send(result)
                # Following is unreachable for a well behaved hook wrapper.
                # Try to force finalizers otherwise postponed till GC action.
                # Note: close() may raise if generator handles GeneratorExit.
                teardown.close()
            except StopIteration as si:
                result = si.value
                exception = None
                continue
            except BaseException as e:
                # Chain exceptions through wrappers for better debugging:
                # preserve the causal relationship between wrapper failures
                # so the full context is available in tracebacks.
                if exception is not None and e is not exception:
                    e.__cause__ = exception
                exception = e
                continue
            _raise_wrapfail(teardown, "has second yield")

    if exception is not None:
        _context_local.current_context = parent_context
        raise exception
    else:
        _context_local.current_context = parent_context
        return result
