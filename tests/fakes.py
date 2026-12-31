"""a stand-in VPS for the blue-green tests: a directory for $HOME and a record of docker commands"""

from unittest.mock import MagicMock


class FakeSFTP:
    def __init__(self, home):
        self.home = str(home)

    def normalize(self, path):
        return self.home

    def open(self, path, mode):
        return open(path, {"r": "rb", "a": "a", "w": "w"}[mode])

    def close(self):
        pass


def fake_client(home):
    client = MagicMock()
    client.open_sftp.side_effect = lambda: FakeSFTP(home)
    return client
