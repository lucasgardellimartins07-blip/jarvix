"""Sessão de UI Automation na thread que atende o comando."""

from contextlib import contextmanager

from comtypes import CoInitialize, CoUninitialize
from comtypes.client import CreateObject, GetModule


@contextmanager
def ui_automation():
    CoInitialize()
    try:
        api = GetModule("UIAutomationCore.dll")
        yield api, CreateObject(api.CUIAutomation, interface=api.IUIAutomation)
    finally:
        CoUninitialize()
