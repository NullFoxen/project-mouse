"""Local software control only. Default CLI server has no capture/model adapters.

Unix-domain stream socket, private parent directory, 0600 socket, same-UID peers.
No TCP, MQTT, hardware access, model calls or service management.
"""
import argparse
import json
import os
from pathlib import Path
import selectors
import socket
import stat
import struct
import threading
import time
from controller import Controller


def default_socket():
    return Path('/tmp') / ('mouse-control-'+str(os.getuid())) / 'control.sock'


class ControlServer:
    def __init__(self, controller, path=None, interval=0.05):
        self.controller = controller
        self.path = Path(path) if path else default_socket()
        self.interval = interval
        self.stop_event = threading.Event()
        self.selector = None
        self.listener = None
        self.control_thread = None
        self.cleanup_thread = None
        self.identity = None
        self.created_parent = False
        self.clients = {}
        self.started = False
        self.closed = False
        self.last_cleanup_error = None

    def _prepare_path(self):
        if not hasattr(os, 'getuid') or not hasattr(socket, 'SO_PEERCRED'):
            raise RuntimeError('Linux/WSL Unix peer credentials required')
        if not self.path.is_absolute() or len(os.fsencode(self.path)) > 100:
            raise ValueError('Use an absolute Unix socket path <=100 bytes')
        parent = self.path.parent
        try:
            parent.mkdir(mode=0o700)
            self.created_parent = True
        except FileExistsError:
            pass
        info = parent.lstat()
        if (not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid()
                or stat.S_IMODE(info.st_mode) != 0o700):
            raise PermissionError('Socket parent must be an owned, real 0700 directory')
        if os.path.lexists(self.path):
            raise FileExistsError('Socket path exists; refusing to replace it')

    def start(self):
        """Explicit local listener startup; never enables the controller."""
        if self.started or self.closed:
            raise RuntimeError('Server instance cannot be restarted')
        try:
            self._prepare_path()
            self.listener = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            self.listener.bind(str(self.path))
            info = self.path.lstat()
            self.identity = (info.st_dev, info.st_ino)
            os.chmod(self.path, 0o600)
            self.listener.listen(32)
            self.listener.setblocking(False)
            self.selector = selectors.DefaultSelector()
            self.selector.register(self.listener, selectors.EVENT_READ)
            self.controller.off()  # Starting a control endpoint always starts OFF.
            self.started = True
            self.control_thread = threading.Thread(target=self._serve, daemon=True,
                                                   name='mouse-control')
            self.cleanup_thread = threading.Thread(target=self._cleanup, daemon=True,
                                                   name='mouse-cleanup')
            self.control_thread.start()
            self.cleanup_thread.start()
            return self
        except BaseException:
            self.close()
            raise

    def _same_user(self, connection):
        credentials = connection.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED,
                                            struct.calcsize('3i'))
        _, uid, _ = struct.unpack('3i', credentials)
        return uid == os.getuid()

    def _drop(self, connection):
        self.clients.pop(connection, None)
        try: self.selector.unregister(connection)
        except (KeyError, ValueError): pass
        connection.close()

    def _respond(self, connection, result):
        state = self.clients[connection]
        state['out'] = (json.dumps(result)+'\n').encode('utf-8')
        self.selector.modify(connection, selectors.EVENT_WRITE)

    def _serve(self):
        try:
            while not self.stop_event.is_set():
                for key, mask in self.selector.select(0.05):
                    connection = key.fileobj
                    if connection is self.listener:
                        connection, _ = self.listener.accept()
                        try:
                            if len(self.clients) >= 32 or not self._same_user(connection):
                                connection.close()
                                continue
                            connection.setblocking(False)
                            self.clients[connection] = {'in': bytearray(), 'out': b'',
                                                        'deadline': time.monotonic()+1}
                            self.selector.register(connection, selectors.EVENT_READ)
                        except Exception:
                            connection.close()
                        continue
                    if connection not in self.clients: continue
                    try:
                        state = self.clients[connection]
                        if mask & selectors.EVENT_READ:
                            data = connection.recv(1024)
                            if not data:
                                self._drop(connection); continue
                            state['in'].extend(data)
                            if len(state['in']) > 128:
                                self._respond(connection, {'ok':False,'error':'COMMAND_TOO_LONG'})
                            elif b'\n' in state['in']:
                                raw = bytes(state['in'])
                                line, rest = raw.split(b'\n',1)
                                try: command = line.decode('ascii')
                                except UnicodeDecodeError: command = ''
                                if rest:
                                    self._respond(connection, {'ok':False,'error':'ONE_COMMAND_PER_CONNECTION'})
                                else:
                                    self._respond(connection,self.controller.control(command))
                        if mask & selectors.EVENT_WRITE:
                            written = connection.send(state['out'])
                            state['out'] = state['out'][written:]
                            if not state['out']: self._drop(connection)
                    except BlockingIOError:
                        pass
                    except (OSError, ValueError):
                        self._drop(connection)
                for connection, state in list(self.clients.items()):
                    if time.monotonic() >= state['deadline']:
                        self._drop(connection)
        finally:
            self.controller.off()
            self.stop_event.set()
            for connection in list(self.clients): self._drop(connection)

    def _cleanup(self):
        while not self.stop_event.wait(self.interval):
            status = self.controller.status()
            if not status['enabled'] and not status['shutdown_verified']:
                try: self.controller.poll_cleanup()
                except RuntimeError:
                    pass  # An explicit ON won the race before cleanup's snapshot.
                except Exception as error:
                    self.last_cleanup_error = type(error).__name__

    def _unlink_owned(self):
        if self.identity is not None:
            try:
                info = self.path.lstat()
                if (info.st_dev, info.st_ino) == self.identity and stat.S_ISSOCK(info.st_mode):
                    self.path.unlink()
            except FileNotFoundError: pass
        if self.created_parent:
            try: self.path.parent.rmdir()
            except OSError: pass  # Never recursively remove user data.

    def close(self):
        """Close endpoint promptly; worker shutdown status remains independent."""
        if self.closed: return
        self.closed = True
        if self.started: self.controller.off()
        self.stop_event.set()
        for thread in (self.control_thread, self.cleanup_thread):
            if thread and thread is not threading.current_thread(): thread.join(timeout=0.5)
        if self.selector:
            for connection in list(self.clients): self._drop(connection)
            self.selector.close()
        if self.listener: self.listener.close()
        self._unlink_owned()

    def __enter__(self): return self.start()
    def __exit__(self, *args): self.close()


def request(command, path=None, timeout=2):
    if command not in ('ON','OFF','STATUS'): raise ValueError('Invalid command')
    path = Path(path) if path else default_socket()
    with socket.socket(socket.AF_UNIX,socket.SOCK_STREAM) as client:
        client.settimeout(timeout)
        client.connect(str(path))
        client.sendall((command+'\n').encode('ascii'))
        data = bytearray()
        while b'\n' not in data:
            chunk = client.recv(4096)
            if not chunk: raise ConnectionError('Control reply ended early')
            data.extend(chunk)
            if len(data)>16384: raise ValueError('Control reply too large')
        return json.loads(data.split(b'\n',1)[0])


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('command',choices=('serve','ON','OFF','STATUS'))
    parser.add_argument('--socket',type=Path,default=None)
    args = parser.parse_args()
    if args.command != 'serve':
        result = request(args.command,args.socket)
        print(json.dumps(result))
        return 0 if result['ok'] else 1
    # Intentionally a state-only controller: no real capture/model/playback wiring.
    with ControlServer(Controller(),args.socket) as server:
        try:
            while server.control_thread.is_alive(): time.sleep(0.1)
        except KeyboardInterrupt:
            pass
    return 0


if __name__ == '__main__': raise SystemExit(main())