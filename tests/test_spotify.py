"""A busca aguarda as faixas da consulta atual antes de dar play."""

import unittest
from contextlib import nullcontext
from dataclasses import replace
from unittest.mock import Mock, patch

from jarvix import spotify


class SpotifySearchTest(unittest.TestCase):
    def test_uses_search_field_when_document_title_is_stale(self) -> None:
        page = Mock(CurrentName="Spotify Premium")
        search = Mock(CurrentName="O que você quer ouvir?")
        search.GetCurrentPropertyValue.return_value = "henrique+mendonca"
        with patch.object(spotify, "_elements", return_value=[search]):
            self.assertTrue(spotify._matches_search(Mock(), Mock(), page, "Henrique Mendonça"))
            self.assertFalse(spotify._matches_search(Mock(), Mock(), page, "Linkin Park"))

    def test_waits_for_new_results_when_search_heading_changes_first(self) -> None:
        previous = spotify._Track("old", "Yellow", ["Coldplay"], object(), False)
        expected = spotify._Track("new", "Hello", ["Adele"], object(), False)
        pages = [Mock(CurrentName=name) for name in ("Busque Yellow | Spotify", "Busque Adele+Hello | Spotify")]
        api, uia = Mock(), Mock()
        with (
            patch.object(spotify, "ui_automation", return_value=nullcontext((api, uia))),
            patch.object(spotify, "_document", side_effect=[pages[0], pages[1], pages[1], pages[1], pages[1]]),
            patch.object(spotify, "_elements", return_value=[]),
            patch.object(spotify, "_track_control", side_effect=[
                previous, previous, expected, expected, replace(expected, playing=True),
            ]) as find_track,
            patch.object(spotify, "_invoke") as invoke,
            patch.object(spotify, "_started_track", None),
            patch.object(spotify.time, "sleep"),
            patch.object(spotify.os, "startfile") as open_uri,
        ):
            self.assertEqual(spotify.play("Adele Hello"), "Hello")

        open_uri.assert_called_once_with("spotify:search:Adele%20Hello")
        invoke.assert_called_once_with(api, expected.button)
        self.assertEqual(find_track.call_count, 5)
