"""``HiveMindService.run()`` stops its network protocols before it returns."""
import socket
import threading
import time
from unittest import mock

import pytest
from hivemind_plugin_manager.protocols import NetworkProtocol
from hivemind_core.service import HiveMindService


class Listener(NetworkProtocol):
    """A real TCP listener that ends when it is told to stop."""

    def __init__(self):
        super().__init__()
        self.ended = threading.Event()
        self.server = socket.create_server(("127.0.0.1", 0))
        self.server.settimeout(0.02)
        self.port = self.server.getsockname()[1]

    def run(self):
        self.thread = threading.current_thread()
        with self.server:
            while not self.ended.is_set():
                try:
                    self.server.accept()[0].close()
                except TimeoutError:
                    pass

    def stop(self):
        self.ended.set()


class FailingStop(Listener):
    def stop(self):
        raise OSError("no stop")


class HangingStop(Listener):
    def stop(self):
        self.ended.wait(30)


class NoStop(Listener):
    stop = NetworkProtocol.stop


@pytest.fixture
def serve(monkeypatch):
    """Runs a service with the given protocols until they listen, then ends it."""
    built = []

    def run(*classes, timeout=5.0):
        monkeypatch.setattr("hivemind_core.service.ClientDatabase", mock.MagicMock())
        service = HiveMindService(identity=mock.MagicMock(), db=mock.MagicMock())
        service.transport_stop_timeout = timeout
        service.hm_protocol = lambda **kw: service.listener
        service.listener = mock.MagicMock()
        service.listener.shutdown.side_effect = lambda: service.at_shutdown.extend(
            p.thread.is_alive() for p in built)
        service.at_shutdown = []
        service._start_rendezvous = lambda hm_protocol: None
        service._connect_upstream = lambda hm_protocol: None
        service._start_presence = lambda: None
        service._status = mock.MagicMock()
        by_name = {str(i): c for i, c in enumerate(classes)}

        def build(name):
            def make(**kw):
                built.append(by_name[name]())
                return built[-1]
            make.__name__ = by_name[name].__name__
            return make

        def until_all_listen():
            for p in built:
                socket.create_connection(("127.0.0.1", p.port), 5).close()

        module = "hivemind_core.service."
        monkeypatch.setattr(module + "init_server_config", lambda: None)
        monkeypatch.setattr(module + "get_server_config",
                            lambda: {"network_protocol": dict.fromkeys(by_name, {})})
        monkeypatch.setattr(module + "get_agent_protocol",
                            lambda: (mock.MagicMock(__name__="Agent"), {}))
        monkeypatch.setattr(module + "get_binary_protocol",
                            lambda: (mock.MagicMock(__name__="Binary"), {}))
        monkeypatch.setattr(module + "NetworkProtocolFactory.get_class", build)
        monkeypatch.setattr(module + "wait_for_exit_signal", until_all_listen)
        start = time.monotonic()
        service.run()
        service.seconds = time.monotonic() - start
        return service, built

    yield run
    for p in built:
        p.ended.set()


def _ended(protocol):
    protocol.thread.join(2)
    try:
        socket.create_server(("127.0.0.1", protocol.port)).close()
    except OSError:
        return False
    return not protocol.thread.is_alive()


def test_every_port_is_free_and_every_thread_ended(serve):
    service, protocols = serve(Listener, Listener)

    # before the protocol handler shuts down: a transport reports its clients to it
    assert service.at_shutdown == [False, False]
    assert all(_ended(p) for p in protocols)
    service._status.set_error.assert_not_called()
    service._status.set_stopping.assert_called_once()


def test_a_stop_that_fails_does_not_keep_the_others(serve):
    service, (failing, good) = serve(FailingStop, Listener)

    assert _ended(good)
    assert failing.thread.is_alive()
    service.listener.shutdown.assert_called_once()


def test_a_stop_that_hangs_has_a_limit_and_does_not_keep_the_others(serve):
    service, (hanging, good) = serve(HangingStop, Listener, timeout=1.0)

    assert 1.0 <= service.seconds < 10
    assert service.at_shutdown == [True, False]
    assert _ended(good)


def test_a_protocol_that_can_not_stop_is_not_waited_for(serve):
    service, _ = serve(NoStop, timeout=20.0)

    assert service.seconds < 10
    service.listener.shutdown.assert_called_once()
