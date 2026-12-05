"""Controle das abas de música e das abas abertas pelo Jarvix."""

import unittest
from contextlib import nullcontext
from unittest.mock import Mock, patch

from jarvix.browser_tabs import BrowserTabError, BrowserTabs


class BrowserTabsTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tabs = BrowserTabs()
        self.window = object()
        self.personal = object()
        self.music = object()
        self.controls = Mock()
        self.controls.tabs.return_value = {(1,): (self.window, self.personal)}
        self.controls.new_tab.return_value = (2,)
        self.open_url = self.enterContext(patch("os.startfile"))
        self.enterContext(patch("jarvix.browser_tabs._controls", return_value=nullcontext(self.controls)))

    def open_first_song(self) -> None:
        self.tabs.open("https://www.youtube.com/watch?v=first", music=True)
        self.controls.tabs.return_value[(2,)] = (self.window, self.music)

    def test_replaces_song_in_the_same_tab(self) -> None:
        self.open_first_song()
        self.tabs.open("https://www.youtube.com/watch?v=second", music=True)

        self.open_url.assert_called_once_with("https://www.youtube.com/watch?v=first")
        self.controls.navigate.assert_called_once_with(self.window, self.music, "https://www.youtube.com/watch?v=second")

    def test_reopens_music_if_its_tab_was_closed_manually(self) -> None:
        self.open_first_song()
        del self.controls.tabs.return_value[(2,)]
        self.controls.new_tab.return_value = (3,)
        self.tabs.open("https://www.youtube.com/watch?v=second", music=True)

        self.open_url.assert_called_with("https://www.youtube.com/watch?v=second")
        self.controls.navigate.assert_not_called()

    def test_failed_navigation_does_not_open_a_duplicate_tab(self) -> None:
        self.open_first_song()
        self.controls.navigate.side_effect = BrowserTabError("A aba da música trocou.")
        with self.assertRaises(BrowserTabError):
            self.tabs.open("https://www.youtube.com/watch?v=second", music=True)

        self.open_url.assert_called_once()

    def test_closes_only_tabs_opened_by_jarvix(self) -> None:
        self.open_first_song()
        self.controls.close_tab.return_value = True

        self.assertEqual(self.tabs.close_opened(), 1)
        self.controls.close_tab.assert_called_once_with(self.music)
        self.assertEqual(self.tabs.close_opened(), 0)

    def test_switching_player_closes_only_the_music_tab(self) -> None:
        self.open_first_song()
        other = object()
        self.controls.new_tab.return_value = (3,)
        self.tabs.open("https://www.google.com/search?q=teste")
        self.controls.tabs.return_value[(3,)] = (self.window, other)
        self.controls.close_tab.return_value = True

        self.assertEqual(self.tabs.close_opened(music_only=True), 1)
        self.controls.close_tab.assert_called_once_with(self.music)
        self.assertEqual(self.tabs.close_opened(), 1)
        self.controls.close_tab.assert_called_with(other)
