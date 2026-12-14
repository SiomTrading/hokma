"""Task 3779: the reset of a socket while a Windows transport closes is not logged; any other error of the loop still is."""
import asyncio

from hokma.core import loopnoise


class _Loop:
    def __init__(self):
        self.seen = []

    def default_exception_handler(self, context):
        self.seen.append(context)


def test_a_reset_in_the_close_of_a_transport_is_dropped():
    loop = _Loop()
    context = {"message": "Exception in callback _ProactorBasePipeTransport._call_connection_lost(None)", "exception": ConnectionResetError(10054, "reset")}
    loopnoise.handler(loop, context)
    assert loop.seen == []


def test_the_same_callback_of_another_transport_is_not_noise():
    loop = _Loop()
    other = {"message": "Exception in callback SomeOtherTransport._call_connection_lost(None)", "exception": ConnectionResetError(10054, "reset")}
    loopnoise.handler(loop, other)
    assert loop.seen == [other]


def test_any_other_error_goes_to_the_default_handler():
    loop = _Loop()
    other = {"message": "Task exception was never retrieved", "exception": ConnectionResetError(10054, "reset")}
    wrong = {"message": "Exception in callback _ProactorBasePipeTransport._call_connection_lost(None)", "exception": ValueError("x")}
    loopnoise.handler(loop, other)
    loopnoise.handler(loop, wrong)
    assert loop.seen == [other, wrong]


def test_the_app_installs_the_handler_always_at_start():
    import inspect

    from hokma.core import app

    source = inspect.getsource(app.create_app)
    assert source.index("loopnoise.install()") < source.index("if auto_update_check:")


def test_install_sets_the_handler_on_the_running_loop():
    async def go():
        loopnoise.install()
        assert asyncio.get_running_loop().get_exception_handler() is loopnoise.handler
    asyncio.run(go())
