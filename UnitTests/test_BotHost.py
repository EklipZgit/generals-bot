import queue
import unittest
from typing import cast
from unittest import mock

from BotHost import BotHostBase, BotHostLiveServer


class BotHostTilePingTests(unittest.TestCase):
    def test_handle_tile_ping_routes_to_bot_comms_queue(self):
        class BotStub:
            pass

        host = object.__new__(BotHostBase)
        host.eklipz_bot = BotStub()
        host.eklipz_bot._tiles_pinged_by_teammate = queue.Queue()
        pinged_tile = object()

        host.handle_tile_ping(pinged_tile)

        self.assertIs(pinged_tile, host.eklipz_bot._tiles_pinged_by_teammate.get_nowait())


class BotHostLifecycleTests(unittest.TestCase):
    """Verify live-game completion reaches the viewer shutdown path."""

    __slots__ = ()

    def test_normal_bot_client_return_notifies_game_over(self) -> None:
        """A game result that ends bot_client.run must still send the final viewer update."""
        host = cast(BotHostLiveServer, BotHostLiveServer.__new__(BotHostLiveServer))
        host.has_viewer = False
        host.bot_client = mock.Mock()
        host.bot_client.run.return_value = None

        with mock.patch.object(host, 'notify_game_over') as notify_game_over:
            host.run()

        notify_game_over.assert_called_once_with()

    def test_game_over_notification_is_idempotent(self) -> None:
        """Duplicate game-end paths must not enqueue duplicate final viewer updates or kill calls."""
        host = cast(BotHostBase, BotHostBase.__new__(BotHostBase))
        host._game_over_notified = False
        host.eklipz_bot = mock.Mock()
        host.has_viewer = True
        host._viewer = mock.Mock()

        with mock.patch('BotHost.BotFfaKillGather.shutdown'):
            host.notify_game_over()
            host.notify_game_over()

        host._viewer.send_update_to_viewer.assert_called_once_with(
            host.eklipz_bot.viewInfo,
            host.eklipz_bot._map,
            isComplete=True)
        host._viewer.kill.assert_called_once_with()

    def test_game_over_before_first_map_closes_viewer_without_final_update(self) -> None:
        """Queue cancellation before game start must still close the viewer without inventing a frame."""
        host = cast(BotHostBase, BotHostBase.__new__(BotHostBase))
        host._game_over_notified = False
        host.eklipz_bot = mock.Mock()
        host.eklipz_bot._map = None
        host.has_viewer = True
        host._viewer = mock.Mock()

        with mock.patch('BotHost.BotFfaKillGather.shutdown'):
            host.notify_game_over()

        host._viewer.send_update_to_viewer.assert_not_called()
        host._viewer.kill.assert_called_once_with()


if __name__ == '__main__':
    unittest.main()
