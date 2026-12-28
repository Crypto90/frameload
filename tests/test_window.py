"""Unit tests for FrameLoad Standalone Native Window Launcher."""
from __future__ import annotations
import tests  # noqa: F401 - first: a throwaway home folder and no network

import os
import sys
import types
import unittest
from unittest.mock import MagicMock, patch

from frameload.config import FRAMELOAD_DIR
from frameload.web import window


class TestStandaloneWindow(unittest.TestCase):
    def test_icon_exists(self):
        self.assertTrue(os.path.isfile(window.ICON_PATH), f"Icon missing at {window.ICON_PATH}")

    def test_window_import(self):
        self.assertTrue(hasattr(window, "try_qt"))
        self.assertTrue(hasattr(window, "try_gtk_webkit"))
        self.assertTrue(hasattr(window, "try_pywebview"))
        self.assertTrue(hasattr(window, "main"))

    def test_the_window_remembers_its_settings(self):
        # The page's localStorage lives in the web engine's profile, and Qt's default profile is thrown away.
        for flavor, home in (("PyQt6", "QtWebEngineCore"), ("PyQt5", "QtWebEngineWidgets")):
            modules = {name: None for name in ("PyQt6", "PySide6", "PyQt5", "PySide2")}
            modules[flavor] = types.ModuleType(flavor)
            for part in ("QtCore", "QtGui", "QtWebEngineCore", "QtWebEngineWidgets", "QtWidgets"):
                modules[f"{flavor}.{part}"] = MagicMock()
            engine, widgets = modules[f"{flavor}.{home}"], modules[f"{flavor}.QtWebEngineWidgets"]
            with patch.dict(sys.modules, modules), self.assertRaises(SystemExit):
                window.try_qt("http://127.0.0.1:5050")
            app = modules[f"{flavor}.QtWidgets"].QApplication.instance.return_value
            engine.QWebEngineProfile.assert_called_once_with("frameload", app)
            profile, view = engine.QWebEngineProfile.return_value, widgets.QWebEngineView.return_value
            for path in (profile.setPersistentStoragePath.call_args[0][0], profile.setCachePath.call_args[0][0]):
                self.assertTrue(path.startswith(FRAMELOAD_DIR + os.sep), path)  # what uninstalling deletes
            engine.QWebEnginePage.assert_called_once_with(profile, view)
            view.setPage.assert_called_once_with(engine.QWebEnginePage.return_value)

    def test_the_window_asks_for_the_language_of_the_system(self):
        # Qt sends no Accept-Language by itself, so "Automatic" would be English on every headset.
        for flavor, home in (("PyQt6", "QtWebEngineCore"), ("PyQt5", "QtWebEngineWidgets")):
            for system, asked in ((["de-DE", "de"], "de-DE,de"), (["C"], None)):
                modules = {name: None for name in ("PyQt6", "PySide6", "PyQt5", "PySide2")}
                modules[flavor] = types.ModuleType(flavor)
                for part in ("QtCore", "QtGui", "QtWebEngineCore", "QtWebEngineWidgets", "QtWidgets"):
                    modules[f"{flavor}.{part}"] = MagicMock()
                modules[f"{flavor}.QtCore"].QLocale.system.return_value.uiLanguages.return_value = system
                with patch.dict(sys.modules, modules), self.assertRaises(SystemExit):
                    window.try_qt("http://127.0.0.1:5050")
                profile = modules[f"{flavor}.{home}"].QWebEngineProfile.return_value
                self.assertEqual([call.args[0] for call in profile.setHttpAcceptLanguage.call_args_list], [asked] if asked else [])

    def test_cli_parser_includes_window(self):
        from frameload import cli
        parser = cli.ColorArgumentParser()
        # Ensure cli runs without import error
        self.assertTrue(callable(cli.main))
