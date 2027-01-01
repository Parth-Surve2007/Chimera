from types import SimpleNamespace

import pytest

from chimera.computer_runtime import WindowsUIABackend


@pytest.mark.parametrize("document,value,expected,source", [
    (None, "Chimera Red", "Chimera Red", "ValuePattern"),
    ("", "Chimera Blue", "Chimera Blue", "ValuePattern"),
    ("Body", "value", "Body", "TextPattern"),
    (None, "", "", "ValuePattern"),
    ("", None, "", "TextPattern"),
    (None, None, "Text Editor", "WindowText"),
])
def test_readback_prefers_editor_data_over_accessible_name(document, value, expected, source):
    item = SimpleNamespace(element_info=SimpleNamespace(process_id=42),
                           window_text=lambda: "Text Editor")
    if document is not None:
        item.iface_text = SimpleNamespace(DocumentRange=SimpleNamespace(GetText=lambda limit: document))
    if value is not None:
        item.iface_value = SimpleNamespace(CurrentValue=value)
    backend = object.__new__(WindowsUIABackend)
    backend._find = lambda hwnd, runtime_id: item
    backend._info = lambda item, hwnd: {"name": "Caption"}
    result = backend.action(99, "editor", "read_text", expected_pid=42)
    assert result["verified"]
    assert (result["source"], result["value"]) == (source, expected)
