from Sim.TextMapLoader import TextMapLoader
from TestBase import TestBase
from base.client.map import MapBase
from base.client.tile import Tile


class PlayerNameLookupTests(TestBase):
    __slots__ = ()

    def _make_map(self, usernames: list[str]) -> MapBase:
        """Build the smallest possible MapBase with the requested player-name list."""
        tile = Tile(0, 0, tile=0, player=0, army=1, tileIndex=0)
        return MapBase(0, None, usernames, 1, [[tile]], '')

    def test_get_player_index_by_name_finds_exact_name(self) -> None:
        """Exact replay usernames resolve to their player index."""
        map = self._make_map(['Human.exe', 'imp25', 'third player'])
        self.assertEqual(0, self.get_player_index_by_name(map, 'Human.exe'))
        self.assertEqual(1, self.get_player_index_by_name(map, 'imp25'))

    def test_get_player_index_by_name_supports_unicode_names(self) -> None:
        """Unicode usernames such as snowman symbols match exactly."""
        map = self._make_map(['Human.exe', '☃', 'imp25'])
        self.assertEqual(1, self.get_player_index_by_name(map, '☃'))

    def test_unicode_txtmap_usernames_load_as_utf8(self) -> None:
        """Replay txtmap username footers preserve non-ASCII names on Windows/cp1252 hosts."""
        data = TextMapLoader.load_data_from_file('UnicodeTestMaps/unicode_usernames.txtmap')
        self.assertEqual('snow☃man=😀 ', data['bUsername'])

    def test_unicode_txtmap_username_resolves_to_player_index(self) -> None:
        """The generated FFA lookup resolves a unicode username loaded from a real txtmap."""
        map, _, _ = self.load_map_and_generals('UnicodeTestMaps/unicode_usernames.txtmap', 1, fill_out_tiles=False)
        self.assertEqual(1, self.get_player_index_by_name(map, 'snow☃man=😀 '))

    def test_get_player_index_by_name_supports_wildcards(self) -> None:
        """* matches any run of characters and ? matches one character for unicode-hostile source edits."""
        map = self._make_map(['Human.exe', 'snow☃man', 'imp25'])
        self.assertEqual(1, self.get_player_index_by_name(map, 'snow*man'))
        self.assertEqual(1, self.get_player_index_by_name(map, 'snow?man'))

    def test_get_player_index_by_name_rejects_missing_names(self) -> None:
        """A typo or stale replay name must fail loudly instead of queueing moves for the wrong player."""
        map = self._make_map(['Human.exe', 'imp25'])
        with self.assertRaises(AssertionError):
            self.get_player_index_by_name(map, 'missing player')

    def test_get_player_index_by_name_rejects_ambiguous_wildcards(self) -> None:
        """Wildcard lookups must identify exactly one player."""
        map = self._make_map(['Human.exe', 'imp25', 'imp26'])
        with self.assertRaises(AssertionError):
            self.get_player_index_by_name(map, 'imp*')

    def test_get_player_index_by_name_rejects_duplicate_exact_names(self) -> None:
        """Duplicate exact usernames cannot be resolved safely by name."""
        map = self._make_map(['Human.exe', 'imp25', 'imp25'])
        with self.assertRaises(AssertionError):
            self.get_player_index_by_name(map, 'imp25')
