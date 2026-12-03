"""Contract tests for the optional background-first Cua Driver adapter."""
from __future__ import annotations

import base64
import json
import pytest
import io
from enum import Enum
from types import SimpleNamespace

from PIL import Image, ImageDraw

from chimera.cua_backend import CuaDriverBackend


class DeliveryMode(Enum):
    BACKGROUND = "background"
    FOREGROUND = "foreground"


class Effect(Enum):
    CONFIRMED = "confirmed"
    UNVERIFIABLE = "unverifiable"
    PARTIAL = "partial"
    REFUSED = "refused"


class Route(Enum):
    ACCESSIBILITY = "accessibility"


class EscalationTarget(Enum):
    FOREGROUND = "foreground"


class EscalationReason(Enum):
    DELIVERY_FAILED = "delivery_failed"


class FakeAPI:
    class ActionTarget:
        @staticmethod
        def WINDOW(*, pid, window_id):
            return {"kind": "window", "pid": pid, "window_id": window_id}

    class ClickPosition:
        @staticmethod
        def ELEMENT(*, element_token):
            return {"kind": "element", "element_token": element_token}

        @staticmethod
        def COORDINATES(*, x, y):
            return {"kind": "coordinates", "x": x, "y": y}

    class InputDeliveryMode:
        BACKGROUND = DeliveryMode.BACKGROUND
        FOREGROUND = DeliveryMode.FOREGROUND

    class ClickButton:
        LEFT = "left"
        RIGHT = "right"
        MIDDLE = "middle"

    class ListAppsInput:
        pass

    class ListWindowsInput:
        def __init__(self, *, pid, on_screen_only):
            self.pid = pid
            self.on_screen_only = on_screen_only

    class GetWindowStateInput:
        def __init__(self, **kwargs):
            self.values = kwargs

    class ClickInput:
        def __init__(self, **kwargs):
            self.values = kwargs

    class DragInput:
        def __init__(self, **kwargs):
            self.values = kwargs


def _png_bytes(draw_count: int | bool = 0) -> bytes:
    image = Image.new("RGB", (100, 100), "white")
    painter = ImageDraw.Draw(image)
    if int(draw_count) >= 1:
        painter.line((18, 18, 42, 42), fill="black", width=4)
    if int(draw_count) >= 2:
        painter.line((42, 42, 74, 74), fill="black", width=4)
    stream = io.BytesIO()
    image.save(stream, format="PNG")
    return stream.getvalue()


class FakeToolRefusal(Exception):
    def __init__(self):
        super().__init__("CUA action refused")
        self.kind = "background_unavailable"
        self.structured_content = {
            "error": {
                "kind": "background_unavailable",
                "message": "background delivery is unavailable for this exact target",
            },
            "escalation": {"recommended": "foreground", "reason": "canvas needs foreground"},
        }


class FakeDriver:
    def __init__(
        self, *, refuse_background=False, refuse_background_draw=False,
        unverifiable_background_draw=False, partial_background_draw=False,
        fail_background_drag_number=None, click_state_transition=False,
    ):
        self.refuse_background = refuse_background
        self.refuse_background_draw = refuse_background_draw
        self.unverifiable_background_draw = unverifiable_background_draw
        self.partial_background_draw = partial_background_draw
        self.fail_background_drag_number = fail_background_drag_number
        self.background_drag_count = 0
        self.click_inputs = []
        self.drag_inputs = []
        self.shutdown_called = False
        self.snapshot_number = 0
        self.after_draw = 0
        self.click_state_transition = click_state_transition
        self.click_selected = False

    async def list_apps(self, _request):
        return SimpleNamespace(apps=[
            SimpleNamespace(pid=4321, name="Paint", running=True, active=True,
                            launch_path="C:/Windows/mspaint.exe", bundle_id=None,
                            kind="desktop", last_used=None),
        ])

    async def list_windows(self, request):
        return SimpleNamespace(windows=[
            SimpleNamespace(
                pid=request.pid, window_id=77, app_name="Paint",
                title="Untitled - Paint",
                bounds=SimpleNamespace(x=0, y=0, width=100, height=100),
                is_on_screen=True, minimized=False,
            ),
        ])

    async def get_window_state(self, request):
        self.snapshot_number += 1
        number = self.snapshot_number
        token = f"s{number:08x}:1"
        element = SimpleNamespace(
            element_index=1,
            element_token=token,
            role="canvas",
            depth=1,
            label="Drawing Canvas",
            value=None,
            value_description=None,
            enabled=True,
            selected=False,
            in_web_content=False,
            actions=["click", "drag"],
            parent_index=0,
            frame=SimpleNamespace(x=210.0, y=110.0, w=80.0, h=80.0),
            min=None,
            max=None,
        )
        elements = [element]
        if self.click_state_transition:
            elements.append(SimpleNamespace(
                element_index=2,
                element_token=f"s{number:08x}:2",
                role="button",
                depth=1,
                label="Save",
                value=None,
                value_description=None,
                enabled=True,
                selected=self.click_selected,
                in_web_content=False,
                actions=["click"],
                parent_index=0,
                frame=SimpleNamespace(x=220.0, y=120.0, w=20.0, h=20.0),
                min=None,
                max=None,
            ))
        screenshot = _png_bytes(self.after_draw) if request.values["include_screenshot"] else None
        images = []
        if screenshot is not None:
            images = [SimpleNamespace(
                mime_type="image/png",
                data_base64=base64.b64encode(screenshot).decode("ascii"),
            )]
        return SimpleNamespace(
            pid=request.values["pid"],
            window_id=request.values["window_id"],
            snapshot_id=f"native-snapshot-{number}",
            app_name="Paint",
            window_title="Untitled - Paint",
            tree_markdown="Window\n  Canvas: Drawing Canvas",
            elements=elements,
            element_count=len(elements),
            total_element_count=len(elements),
            returned_element_count=len(elements),
            filtered_element_count=0,
            elements_complete=True,
            degraded=False,
            degraded_reason=None,
            truncated=False,
            truncation_reason=None,
            truncation_hint=None,
            tree_format="elements",
            since=None,
            since_status=None,
            tree_diff=None,
            screenshot_width=100 if screenshot else None,
            screenshot_height=100 if screenshot else None,
            screenshot_scale=1.0 if screenshot else None,
            screenshot_mime_type="image/png" if screenshot else None,
            screenshot_file_path=None,
            screenshot_frame_valid=bool(screenshot),
            window_bounds=SimpleNamespace(x=200, y=100, width=100, height=100),
            images=images,
        )

    async def click(self, request):
        self.click_inputs.append(request.values)
        if request.values["delivery_mode"] is DeliveryMode.BACKGROUND and self.refuse_background:
            raise FakeToolRefusal()
        if self.click_state_transition:
            self.click_selected = True
        return SimpleNamespace(
            effect=Effect.CONFIRMED,
            route=Route.ACCESSIBILITY,
            summary="The exact UIA element was clicked.",
            error=None,
            hint=None,
            escalation=None,
        )

    async def drag(self, request):
        self.drag_inputs.append(request.values)
        if request.values["delivery_mode"] is DeliveryMode.BACKGROUND:
            self.background_drag_count += 1
        if (
            request.values["delivery_mode"] is DeliveryMode.BACKGROUND
            and (
                self.refuse_background_draw
                or self.background_drag_count == self.fail_background_drag_number
            )
        ):
            raise FakeToolRefusal()
        if (
            request.values["delivery_mode"] is DeliveryMode.BACKGROUND
            and self.partial_background_draw
        ):
            return SimpleNamespace(
                effect=Effect.PARTIAL,
                route=Route.ACCESSIBILITY,
                summary="The canvas drag may have been partially applied.",
                error=None,
                hint="Foreground delivery may be required by this canvas.",
                escalation=SimpleNamespace(
                    recommended="foreground", reason="partial delivery is ambiguous",
                ),
            )
        if (
            request.values["delivery_mode"] is DeliveryMode.BACKGROUND
            and self.unverifiable_background_draw
        ):
            return SimpleNamespace(
                effect=Effect.UNVERIFIABLE,
                route=Route.ACCESSIBILITY,
                summary="Background drag delivery is unverifiable.",
                error=None,
                hint="Foreground delivery may be required by this canvas.",
                escalation=SimpleNamespace(
                    recommended="foreground", reason="canvas did not apply background input",
                ),
            )
        self.after_draw += 1
        return SimpleNamespace(
            effect=Effect.CONFIRMED,
            route=Route.ACCESSIBILITY,
            summary="The exact canvas drag was delivered.",
            error=None,
            hint=None,
            escalation=None,
        )

    async def shutdown(self):
        self.shutdown_called = True


def _backend(driver):
    return CuaDriverBackend(driver_factory=lambda: driver, api=FakeAPI, timeout_seconds=5)


def test_cua_snapshot_is_bound_to_exact_conversation_process_window_and_token():
    driver = FakeDriver()
    backend = _backend(driver)
    try:
        inspected = backend.inspect_window("conversation-a", 4321, 77)
        assert inspected["status"] == "completed"
        assert inspected["provider"] == "cua_driver"
        assert inspected["action_tokens_available"] is True
        snapshot_ref = inspected["snapshot_ref"]
        element_token = inspected["elements"][0]["element_token"]

        foreign_owner = backend.click(
            "conversation-b", 4321, 77, snapshot_ref,
            element_token=element_token,
        )
        foreign_window = backend.click(
            "conversation-a", 4321, 78, snapshot_ref,
            element_token=element_token,
        )
        assert foreign_owner["status"] == "blocked"
        assert foreign_window["status"] == "blocked"
        assert driver.click_inputs == []

        result = backend.click(
            "conversation-a", 4321, 77, snapshot_ref,
            element_token=element_token,
        )
        assert result["status"] == "completed"
        assert result["verified"] is False
        assert result["snapshot_invalidated"] is True
        assert driver.click_inputs[0]["delivery_mode"] is DeliveryMode.BACKGROUND
    finally:
        backend.close()



def test_cua_click_records_expected_state_transition_from_fresh_accessibility_snapshots():
    driver = FakeDriver(click_state_transition=True)
    backend = _backend(driver)
    expected = {
        "kind": "element_property",
        "role": "button",
        "label": "Save",
        "property": "selected",
        "value": True,
    }
    try:
        before = backend.inspect_window("conversation-a", 4321, 77)
        save_token = before["elements"][1]["element_token"]
        clicked = backend.click(
            "conversation-a", 4321, 77, before["snapshot_ref"],
            element_token=save_token, expected_state=expected,
        )
        assert clicked["status"] == "completed"
        assert clicked["verified"] is False
        assert clicked["_expected_state_precondition_satisfied"] is False
        assert clicked["_source_snapshot_id"] == before["snapshot_id"]

        after = backend.inspect_window("conversation-a", 4321, 77)
        satisfied, details = CuaDriverBackend.evaluate_expected_state(after, expected)
        assert satisfied is True
        assert details["match_count"] == 1
        assert after["snapshot_id"] != before["snapshot_id"]
    finally:
        backend.close()


def test_cua_expected_state_requires_complete_unambiguous_exact_accessibility_assertion():
    valid = {
        "kind": "element_property",
        "role": "button",
        "label": "Save",
        "property": "selected",
        "value": True,
    }
    assert CuaDriverBackend.validate_expected_state(valid) == valid

    invalid = [
        {**valid, "property": "value"},
        {**valid, "value": 1},
        {**valid, "extra": "ignored"},
        {"kind": "element_present", "role": "button", "label": " "},
        {"kind": "element_absent", "role": "button", "label": "Save", "value": False},
    ]
    for assertion in invalid:
        with pytest.raises(ValueError):
            CuaDriverBackend.validate_expected_state(assertion)

    incomplete = {
        "status": "completed",
        "degraded": False,
        "truncated": False,
        "elements_complete": False,
        "element_count": 1,
        "total_element_count": 1,
        "elements": [{"role": "button", "label": "Save", "selected": True}],
    }
    satisfied, details = CuaDriverBackend.evaluate_expected_state(incomplete, valid)
    assert satisfied is None
    assert "incomplete" in details["reason"]

    ambiguous = {
        **incomplete,
        "elements_complete": True,
        "elements": [
            {"role": "button", "label": "Save", "selected": True},
            {"role": "button", "label": "Save", "selected": True},
        ],
        "element_count": 2,
        "total_element_count": 2,
    }
    satisfied, details = CuaDriverBackend.evaluate_expected_state(ambiguous, valid)
    assert satisfied is None
    assert "exactly one" in details["reason"]


def test_cua_click_rejects_invalid_expected_state_before_input_delivery():
    driver = FakeDriver(click_state_transition=True)
    backend = _backend(driver)
    try:
        before = backend.inspect_window("conversation-a", 4321, 77)
        rejected = backend.click(
            "conversation-a", 4321, 77, before["snapshot_ref"],
            element_token=before["elements"][1]["element_token"],
            expected_state={
                "kind": "element_property", "role": "button", "label": "Save",
                "property": "value", "value": True,
            },
        )
        assert rejected["status"] == "blocked"
        assert driver.click_inputs == []
    finally:
        backend.close()


def test_cua_background_refusal_never_auto_escalates_and_requires_fresh_approved_retry():
    driver = FakeDriver(refuse_background=True)
    backend = _backend(driver)
    try:
        initial = backend.inspect_window("conversation-a", 4321, 77)
        token = initial["elements"][0]["element_token"]
        snapshot_ref = initial["snapshot_ref"]

        # Foreground is blocked before a background refusal exists.
        blocked = backend.click(
            "conversation-a", 4321, 77, snapshot_ref,
            element_token=token, foreground=True,
        )
        assert blocked["status"] == "blocked"
        assert driver.click_inputs == []

        refused = backend.click(
            "conversation-a", 4321, 77, snapshot_ref,
            element_token=token, foreground=False,
        )
        assert refused["status"] == "background_unavailable"
        assert refused["foreground_escalation_used"] is False
        assert refused["foreground_retry_available"] is True
        assert refused["driver_error_code"] == "background_unavailable"
        assert refused["foreground_retry"] == "computer.cua_click_foreground"
        assert backend.can_foreground_retry("conversation-a", 4321) is True
        assert len(driver.click_inputs) == 1
        assert driver.click_inputs[0]["delivery_mode"] is DeliveryMode.BACKGROUND

        # The refused snapshot is invalidated; fresh inspection is mandatory.
        fresh = backend.inspect_window("conversation-a", 4321, 77)
        fresh_token = fresh["elements"][0]["element_token"]
        foreground = backend.click(
            "conversation-a", 4321, 77, fresh["snapshot_ref"],
            element_token=fresh_token, foreground=True,
        )
        assert foreground["status"] == "completed"
        assert foreground["foreground_escalation_used"] is True
        assert len(driver.click_inputs) == 2
        assert driver.click_inputs[1]["delivery_mode"] is DeliveryMode.FOREGROUND
    finally:
        backend.close()


def test_cua_coordinates_require_valid_screenshot_and_remain_window_local():
    driver = FakeDriver()
    backend = _backend(driver)
    try:
        no_image = backend.inspect_window("conversation-a", 4321, 77)
        rejected = backend.click(
            "conversation-a", 4321, 77, no_image["snapshot_ref"],
            x=30, y=30,
        )
        assert rejected["status"] == "blocked"
        assert driver.click_inputs == []

        captured = backend.inspect_window(
            "conversation-a", 4321, 77, include_screenshot=True,
        )
        accepted = backend.click(
            "conversation-a", 4321, 77, captured["snapshot_ref"],
            x=30, y=30,
        )
        assert accepted["status"] == "completed"
        assert accepted["verified"] is False
        position = driver.click_inputs[0]["position"]
        assert position["kind"] == "coordinates"
        assert position["x"] == 30
        assert position["y"] == 30
    finally:
        backend.close()


def test_cua_draw_path_reobserves_each_segment_and_reports_pixel_evidence_not_semantics():
    driver = FakeDriver()
    backend = _backend(driver)
    try:
        state = backend.inspect_window(
            "conversation-a", 4321, 77, include_screenshot=True,
        )
        element_token = state["elements"][0]["element_token"]
        result = backend.draw_path(
            "conversation-a", 4321, 77, state["snapshot_ref"], element_token,
            [[[0.1, 0.1], [0.9, 0.9]]],
        )
        assert result["status"] == "completed"
        assert result["accepted_segments"] == 1
        assert result["verified"] is True
        assert result["verification_type"] == "pixel_diff_only"
        assert result["semantic_verified"] is False
        assert result["snapshot_ref_after"]
        assert driver.drag_inputs[0]["from_x"] == 18
        assert driver.drag_inputs[0]["from_y"] == 18
        assert driver.drag_inputs[0]["to_x"] == 82
        assert driver.drag_inputs[0]["to_y"] == 82
        assert driver.drag_inputs[0]["delivery_mode"] is DeliveryMode.BACKGROUND
    finally:
        backend.close()





def test_cua_canvas_background_refusal_enables_only_exact_approved_foreground_retry():
    driver = FakeDriver(refuse_background_draw=True)
    backend = _backend(driver)
    strokes = [[[0.1, 0.1], [0.9, 0.9]]]
    try:
        initial = backend.inspect_window(
            "conversation-a", 4321, 77, include_screenshot=True,
        )
        initial_token = initial["elements"][0]["element_token"]
        refusal = backend.draw_path(
            "conversation-a", 4321, 77, initial["snapshot_ref"],
            initial_token, strokes,
        )
        assert refusal["status"] == "background_unavailable"
        assert refusal["foreground_retry_available"] is True
        assert refusal["foreground_retry"] == "computer.cua_draw_path_foreground"
        assert refusal["snapshot_invalidated"] is True
        assert backend.can_foreground_draw_retry("conversation-a", 4321) is True
        assert driver.drag_inputs[0]["delivery_mode"] is DeliveryMode.BACKGROUND

        fresh = backend.inspect_window(
            "conversation-a", 4321, 77, include_screenshot=True,
        )
        fresh_token = fresh["elements"][0]["element_token"]

        # The explicit retry cannot alter the original approved stroke plan.
        altered = backend.draw_path(
            "conversation-a", 4321, 77, fresh["snapshot_ref"],
            fresh_token, [[[0.1, 0.1], [0.8, 0.8]]], foreground=True,
        )
        assert altered["status"] == "blocked"
        assert len(driver.drag_inputs) == 1

        # The same plan may be retried once, but only with a fresh token/snapshot.
        changed_timing = backend.draw_path(
            "conversation-a", 4321, 77, fresh["snapshot_ref"],
            fresh_token, strokes, duration_ms=300, foreground=True,
        )
        assert changed_timing["status"] == "blocked"
        assert len(driver.drag_inputs) == 1

        accepted = backend.draw_path(
            "conversation-a", 4321, 77, fresh["snapshot_ref"],
            fresh_token, strokes, foreground=True,
        )
        assert accepted["status"] == "completed"
        assert accepted["verified"] is True
        assert accepted["semantic_verified"] is False
        assert accepted["foreground_delivery_used"] is True
        assert driver.drag_inputs[-1]["delivery_mode"] is DeliveryMode.FOREGROUND
        assert backend.can_foreground_draw_retry("conversation-a", 4321) is False

        fresh_again = backend.inspect_window(
            "conversation-a", 4321, 77, include_screenshot=True,
        )
        second_retry = backend.draw_path(
            "conversation-a", 4321, 77, fresh_again["snapshot_ref"],
            fresh_again["elements"][0]["element_token"], strokes, foreground=True,
        )
        assert second_retry["status"] == "blocked"
        assert len(driver.drag_inputs) == 2
    finally:
        backend.close()


def test_cua_retry_after_completed_segment_contains_only_unfinished_strokes():
    driver = FakeDriver(fail_background_drag_number=2)
    backend = _backend(driver)
    strokes = [[[0.1, 0.1], [0.4, 0.4], [0.8, 0.8]]]
    try:
        initial = backend.inspect_window(
            "conversation-a", 4321, 77, include_screenshot=True,
        )
        result = backend.draw_path(
            "conversation-a", 4321, 77, initial["snapshot_ref"],
            initial["elements"][0]["element_token"], strokes,
        )
        assert result["status"] == "partial"
        assert result["segments_sent"] == 1
        assert result["foreground_retry_available"] is True
        assert result["retry_strokes"] == [[[0.4, 0.4], [0.8, 0.8]]]
        assert len(driver.drag_inputs) == 2
        assert driver.drag_inputs[0]["delivery_mode"] is DeliveryMode.BACKGROUND
        assert driver.drag_inputs[1]["delivery_mode"] is DeliveryMode.BACKGROUND

        # The refusal invalidated its snapshot; the continuation needs a
        # screenshot-bearing observation of the same canvas.
        fresh = backend.inspect_window(
            "conversation-a", 4321, 77, include_screenshot=True,
        )
        retry = backend.draw_path(
            "conversation-a", 4321, 77, fresh["snapshot_ref"],
            fresh["elements"][0]["element_token"], result["retry_strokes"],
            foreground=True,
        )
        assert retry["status"] == "completed"
        assert retry["verified"] is True
        assert retry["semantic_verified"] is False
        assert driver.drag_inputs[-1]["delivery_mode"] is DeliveryMode.FOREGROUND
        assert driver.drag_inputs[-1]["from_x"] == 42
        assert driver.drag_inputs[-1]["from_y"] == 42
        assert driver.drag_inputs[-1]["to_x"] == 74
        assert driver.drag_inputs[-1]["to_y"] == 74
        assert len(driver.drag_inputs) == 3
    finally:
        backend.close()


def test_cua_unverifiable_noop_uses_fresh_pixel_evidence_and_retries_only_remaining_strokes():
    driver = FakeDriver(unverifiable_background_draw=True)
    backend = _backend(driver)
    strokes = [[[0.1, 0.1], [0.4, 0.4], [0.9, 0.9]]]
    try:
        initial = backend.inspect_window(
            "conversation-a", 4321, 77, include_screenshot=True,
        )
        result = backend.draw_path(
            "conversation-a", 4321, 77, initial["snapshot_ref"],
            initial["elements"][0]["element_token"], strokes,
        )
        assert result["status"] == "background_unavailable"
        assert result["foreground_retry_available"] is True
        assert result["segments_sent"] == 0
        assert result["retry_strokes"] == [[[0.1, 0.1], [0.4, 0.4], [0.9, 0.9]]]
        assert result["snapshot_ref_after"]
        assert result["verification_snapshot"]["snapshot_ref"] == result["snapshot_ref_after"]
        assert backend.can_foreground_draw_retry("conversation-a", 4321) is True
        assert driver.drag_inputs[0]["delivery_mode"] is DeliveryMode.BACKGROUND

        retry = backend.draw_path(
            "conversation-a", 4321, 77, result["snapshot_ref_after"],
            result["verification_snapshot"]["elements"][0]["element_token"],
            result["retry_strokes"], foreground=True,
        )
        assert retry["status"] == "completed"
        assert retry["verified"] is True
        assert retry["foreground_delivery_used"] is True
        assert driver.drag_inputs[-1]["delivery_mode"] is DeliveryMode.FOREGROUND
    finally:
        backend.close()


def test_cua_partial_background_delivery_never_offers_foreground_replay():
    driver = FakeDriver(partial_background_draw=True)
    backend = _backend(driver)
    try:
        state = backend.inspect_window(
            "conversation-a", 4321, 77, include_screenshot=True,
        )
        result = backend.draw_path(
            "conversation-a", 4321, 77, state["snapshot_ref"],
            state["elements"][0]["element_token"],
            [[[0.1, 0.1], [0.9, 0.9]]],
        )
        assert result["status"] == "blocked"
        assert result["verified"] is False
        assert result.get("foreground_retry_available") is not True
        assert backend.can_foreground_draw_retry("conversation-a", 4321) is False
        assert len(driver.drag_inputs) == 1
        assert driver.drag_inputs[0]["delivery_mode"] is DeliveryMode.BACKGROUND
    finally:
        backend.close()


def test_cua_foreground_drawing_is_blocked_without_exact_background_refusal():
    driver = FakeDriver()
    backend = _backend(driver)
    try:
        state = backend.inspect_window(
            "conversation-a", 4321, 77, include_screenshot=True,
        )
        blocked = backend.draw_path(
            "conversation-a", 4321, 77, state["snapshot_ref"],
            state["elements"][0]["element_token"],
            [[[0.1, 0.1], [0.9, 0.9]]], foreground=True,
        )
        assert blocked["status"] == "blocked"
        assert driver.drag_inputs == []
    finally:
        backend.close()


def test_agent_runtime_validates_foreground_drawing_as_the_same_bounded_canvas_contract():
    from chimera.agent_runtime import AgentRuntime
    valid = {
        "session_id": "authorized-session",
        "window_id": 77,
        "snapshot_ref": "fresh-snapshot",
        "canvas_element_token": "fresh-canvas-token",
        "strokes": [[[0.1, 0.1], [0.9, 0.9]]],
        "duration_ms": 240,
        "steps": 12,
    }
    assert AgentRuntime._validate_arguments(
        "computer.cua_draw_path_foreground", valid,
    ) is None
    missing_timing = {key: value for key, value in valid.items() if key != "duration_ms"}
    with pytest.raises(ValueError, match="duration_ms"):
        AgentRuntime._validate_arguments(
            "computer.cua_draw_path_foreground", missing_timing,
        )
    missing_steps = {key: value for key, value in valid.items() if key != "steps"}
    with pytest.raises(ValueError, match="steps"):
        AgentRuntime._validate_arguments(
            "computer.cua_draw_path_foreground", missing_steps,
        )
    invalid = {**valid, "strokes": [[[0.1, 0.1], [1.0, 0.9]]]}
    with pytest.raises(ValueError, match="normalized"):
        AgentRuntime._validate_arguments(
            "computer.cua_draw_path_foreground", invalid,
        )


def test_cua_draw_path_rejects_out_of_bounds_and_oversized_strokes():
    driver = FakeDriver()
    backend = _backend(driver)
    try:
        state = backend.inspect_window(
            "conversation-a", 4321, 77, include_screenshot=True,
        )
        token = state["elements"][0]["element_token"]
        bad_point = backend.draw_path(
            "conversation-a", 4321, 77, state["snapshot_ref"], token,
            [[[0.1, 0.1], [1.0, 0.9]]],
        )
        assert bad_point["status"] == "blocked"
        assert driver.drag_inputs == []
    finally:
        backend.close()


def test_cua_refusal_without_explicit_foreground_recommendation_cannot_escalate():
    class NoEscalationDriver(FakeDriver):
        async def click(self, request):
            self.click_inputs.append(request.values)
            exc = FakeToolRefusal()
            exc.structured_content = {
                "error": {"kind": "background_unavailable"},
                "escalation": {"recommended": "stop", "reason": "target is unsupported"},
            }
            raise exc

    driver = NoEscalationDriver(refuse_background=True)
    backend = _backend(driver)
    try:
        state = backend.inspect_window("conversation-a", 4321, 77)
        refusal = backend.click(
            "conversation-a", 4321, 77, state["snapshot_ref"],
            element_token=state["elements"][0]["element_token"],
        )
        assert refusal["status"] == "background_unavailable"
        assert refusal["foreground_retry_available"] is False
        assert "foreground_retry" not in refusal
        assert backend.can_foreground_retry("conversation-a", 4321) is False
    finally:
        backend.close()


def test_cua_discovery_contract_returns_bounded_application_and_exact_window_metadata():
    driver = FakeDriver()
    backend = _backend(driver)
    try:
        apps = backend.list_apps()
        assert apps["status"] == "completed"
        assert apps["apps"][0]["pid"] == 4321
        windows = backend.list_windows(4321)
        assert windows["status"] == "completed"
        assert windows["windows"][0]["window_id"] == 77
        assert windows["windows"][0]["pid"] == 4321
    finally:
        backend.close()


def test_cua_snapshot_image_is_available_only_for_the_exact_fresh_screenshot():
    driver = FakeDriver()
    backend = _backend(driver)
    try:
        state = backend.inspect_window(
            "conversation-a", 4321, 77, include_screenshot=True,
        )
        image, error = backend.snapshot_image(
            "conversation-a", 4321, 77, state["snapshot_ref"],
        )
        assert error is None
        assert image is not None
        assert image.size == (100, 100)

        foreign, foreign_error = backend.snapshot_image(
            "conversation-b", 4321, 77, state["snapshot_ref"],
        )
        assert foreign is None
        assert "different conversation" in foreign_error
    finally:
        backend.close()


def test_agent_runtime_validates_cua_click_forms_before_permission_prompt():
    from chimera.agent_runtime import AgentRuntime

    valid_token = {
        "session_id": "authorized-session",
        "window_id": 77,
        "snapshot_ref": "fresh-snapshot",
        "element_token": "s00000001:1",
    }
    assert AgentRuntime._validate_arguments(
        "computer.cua_click", valid_token,
    ) is None

    valid_pixels = {
        "session_id": "authorized-session",
        "window_id": 77,
        "snapshot_ref": "fresh-snapshot",
        "x": 32.5,
        "y": 48,
    }
    assert AgentRuntime._validate_arguments(
        "computer.cua_click", valid_pixels,
    ) is None

    valid_expected = {
        **valid_token,
        "expected_state": {
            "kind": "element_property", "role": "button", "label": "Save",
            "property": "selected", "value": True,
        },
    }
    assert AgentRuntime._validate_arguments("computer.cua_click", valid_expected) is None
    for expected_state in [
        {"kind": "element_property", "role": "button", "label": "Save", "property": "value", "value": True},
        {"kind": "element_present", "role": "button", "label": "Save", "unknown": True},
    ]:
        with pytest.raises(ValueError, match="expected_state"):
            AgentRuntime._validate_arguments(
                "computer.cua_click", {**valid_token, "expected_state": expected_state},
            )

    invalid = [
        {key: value for key, value in valid_token.items() if key != "element_token"},
        {**valid_token, "x": 1, "y": 2},
        {**valid_pixels, "y": True},
        {**valid_token, "window_id": True},
    ]
    for arguments in invalid:
        with pytest.raises(ValueError):
            AgentRuntime._validate_arguments("computer.cua_click", arguments)


def test_cua_mutations_remain_build_mode_only_and_registered_as_approved_actions():
    from chimera.task_execution import TaskPolicy
    from chimera.tools import tool_catalog

    operations = tool_catalog()["operations"]
    assert operations["computer.cua_click"]["permission"] == "computer.input"
    assert operations["computer.cua_draw_path"]["permission"] == "computer.input"
    assert operations["computer.cua_capture_window"]["permission"] == "computer.screenshot"
    assert operations["computer.cua_click_foreground"]["permission"] == "computer.input.foreground"
    assert operations["computer.cua_draw_path_foreground"]["permission"] == "computer.input.foreground"

    with pytest.raises(PermissionError, match="read-only"):
        TaskPolicy.validate(
            "plan", "computer.cua_click_foreground", "computer.input.foreground",
        )
    with pytest.raises(PermissionError, match="read-only"):
        TaskPolicy.validate(
            "plan", "computer.cua_draw_path_foreground", "computer.input.foreground",
        )
    assert TaskPolicy.validate(
        "build", "computer.cua_click_foreground", "computer.input.foreground",
    )
    assert TaskPolicy.validate(
        "build", "computer.cua_draw_path_foreground", "computer.input.foreground",
    )


def test_agent_catalog_hides_foreground_cua_tool_until_matching_refusal(tmp_path, monkeypatch):
    from types import SimpleNamespace
    import chimera.agent_runtime as agent_runtime_module
    import chimera.applications.registry as application_registry_module
    import chimera.applications.dispatch as application_dispatch_module
    from chimera.agent_runtime import AgentRuntime, AgentSessionStore

    class FakeComputer:
        def __init__(self):
            self.uia = object()
            self.visual_perception = object()
            self.cua = object()
            self.sessions = {
                "cua-session": SimpleNamespace(
                    session_id="cua-session",
                    pid=4321,
                    executable="C:/Windows/mspaint.exe",
                    process_create_time=12.0,
                    owner_session_id="conversation-a",
                )
            }
            self.foreground_ready = False
            self.foreground_draw_ready = False

        def _identity_is_current(self, _identity):
            return True

        def interaction_inventory(self):
            return []

        def cua_foreground_retry_available(self, _app_session_id, _owner_session_id):
            return self.foreground_ready

        def cua_foreground_draw_retry_available(self, _app_session_id, _owner_session_id):
            return self.foreground_draw_ready

    fake_computer = FakeComputer()
    # This is a pure catalog-policy test. Do not initialize COM/UIA or scan
    # installed application connectors on the hosted Windows test runner.
    monkeypatch.setattr(
        agent_runtime_module, "ComputerSessionManager",
        lambda: fake_computer,
    )
    empty_registry = SimpleNamespace(discover_all=lambda: None)
    monkeypatch.setattr(
        application_registry_module, "get_application_registry",
        lambda: empty_registry,
    )
    monkeypatch.setattr(
        application_dispatch_module, "application_tool_catalog",
        lambda _registry: [],
    )
    runtime = AgentRuntime(
        AgentSessionStore(tmp_path / "agent.sqlite"),
        provider=object(),
    )
    session = {"session_id": "conversation-a", "workspace": None, "mode": "build"}

    before = runtime._protocol_catalog(session)
    before_ids = {item["id"] for item in before["tools"]}
    assert "computer.cua_click" in before_ids
    assert "computer.cua_draw_path" in before_ids
    assert "computer.cua_click_foreground" not in before_ids
    assert "computer.cua_draw_path_foreground" not in before_ids

    fake_computer.foreground_ready = True
    fake_computer.foreground_draw_ready = True
    after = runtime._protocol_catalog(session)
    after_ids = {item["id"] for item in after["tools"]}
    assert "computer.cua_click_foreground" in after_ids
    assert "computer.cua_draw_path_foreground" in after_ids


def test_manager_restricts_cua_windows_to_launch_approved_hwnd_set():
    from types import SimpleNamespace
    from chimera.computer_runtime import ComputerSessionManager

    class FakeWindowsBackend:
        def window_process_id(self, hwnd):
            return 4321 if hwnd in {77, 78} else None

    class FakeCua:
        def __init__(self):
            self.inspect_calls = []
            self.click_calls = []
            self.draw_calls = []

        def list_windows(self, pid):
            return {
                "status": "completed",
                "windows": [
                    {"pid": pid, "window_id": 77, "title": "Approved"},
                    {"pid": pid, "window_id": 78, "title": "Same process, unapproved window"},
                ],
                "count": 2,
            }

        def inspect_window(self, owner, pid, window_id, **kwargs):
            self.inspect_calls.append((owner, pid, window_id))
            return {"status": "completed", "snapshot_ref": "fresh"}

        def click(self, *args, **kwargs):
            self.click_calls.append((args, kwargs))
            return {"status": "action_returned"}

        def draw_path(self, *args, **kwargs):
            self.draw_calls.append((args, kwargs))
            return {"status": "completed"}

    manager = ComputerSessionManager.__new__(ComputerSessionManager)
    manager.backend = FakeWindowsBackend()
    manager.cua = FakeCua()
    identity = SimpleNamespace(
        pid=4321,
        executable="C:/Windows/mspaint.exe",
        authorized_hwnds=(77,),
    )
    manager._cua_authorized_identity = lambda _app, _owner: identity

    listing = manager.cua_list_windows("app-session", "conversation-a")
    assert listing["status"] == "completed"
    assert [window["window_id"] for window in listing["windows"]] == [77]
    assert listing["rejected_unapproved_windows"] == 1

    approved_inspection = manager.cua_inspect_window(
        "app-session", "conversation-a", 77,
    )
    assert approved_inspection["status"] == "completed"
    rejected_inspection = manager.cua_inspect_window(
        "app-session", "conversation-a", 78,
    )
    assert rejected_inspection["status"] == "blocked"
    assert len(manager.cua.inspect_calls) == 1

    rejected_click = manager.cua_click(
        "app-session", "conversation-a", 78, "snapshot",
        element_token="s00000001:1",
    )
    assert rejected_click["status"] == "blocked"
    rejected_draw = manager.cua_draw_path(
        "app-session", "conversation-a", 78, "snapshot",
        "s00000001:1", [[[0.1, 0.1], [0.9, 0.9]]],
    )
    assert rejected_draw["status"] == "blocked"
    assert manager.cua.click_calls == []
    assert manager.cua.draw_calls == []



def _seed_expected_state_cua_manager(*, precondition_satisfied=False, fresh_snapshot=None):
    from types import SimpleNamespace
    from chimera.computer_runtime import ComputerSessionManager

    class FakeWindowsBackend:
        def window_process_id(self, hwnd):
            return 4321 if hwnd == 77 else None

    class FakeCua:
        def __init__(self):
            self.inspect_calls = []

        def click(self, *args, **kwargs):
            return {
                "status": "completed",
                "verified": False,
                "_expected_state_precondition_satisfied": precondition_satisfied,
                "_source_snapshot_id": "source-snapshot",
            }

        def inspect_window(self, owner, pid, window_id, *, include_screenshot=False):
            self.inspect_calls.append((owner, pid, window_id, include_screenshot))
            return fresh_snapshot

    manager = ComputerSessionManager.__new__(ComputerSessionManager)
    manager.backend = FakeWindowsBackend()
    manager.cua = FakeCua()
    manager._cua_click_receipts = {}
    identity = SimpleNamespace(
        pid=4321,
        executable="C:/Windows/mspaint.exe",
        owner_session_id="conversation-a",
        session_id="app-session",
        authorized_hwnds=(77,),
    )
    manager.sessions = {"app-session": identity}
    manager._identity_is_current = lambda _identity: True
    manager._cua_authorized_identity = lambda _app, _owner: identity
    manager.fresh_test_snapshot = fresh_snapshot
    return manager


def _expected_save_snapshot(*, selected=True, status="completed", complete=True):
    return {
        "status": status,
        "pid": 4321,
        "window_id": 77,
        "snapshot_id": "post-click-snapshot",
        "degraded": False,
        "truncated": False,
        "elements_complete": complete,
        "element_count": 1,
        "total_element_count": 1,
        "elements": [{
            "role": "button",
            "label": "Save",
            "enabled": True,
            "selected": selected,
        }],
    }


def test_cua_click_verifier_requires_fresh_transition_and_consumes_receipt():
    from chimera.action_verification import ActionVerifier

    expected = {
        "kind": "element_property", "role": "button", "label": "Save",
        "property": "selected", "value": True,
    }
    manager = _seed_expected_state_cua_manager(fresh_snapshot=_expected_save_snapshot())
    arguments = {
        "session_id": "app-session", "window_id": 77,
        "snapshot_ref": "pre-click-ref", "element_token": "save-token",
        "expected_state": expected,
    }
    delivered = manager.cua_click(
        "app-session", "conversation-a", 77, "pre-click-ref",
        element_token="save-token", expected_state=expected,
    )
    assert delivered["status"] == "completed"
    assert delivered["verified"] is False
    assert delivered["verification"] == "pending_fresh_cua_accessibility_readback"
    assert "_source_snapshot_id" not in delivered
    assert "_expected_state_precondition_satisfied" not in delivered

    verifier = ActionVerifier()
    result = verifier.verify(
        "computer.cua_click", arguments,
        {"status": "completed", "data": delivered},
        connector=manager, action_id="cua_click", session_id="conversation-a",
    )
    assert result.status == "verified"
    assert result.evidence["comparison"] == "fresh_cua_accessibility_tree_expected_state_transition"
    assert result.evidence["precondition_satisfied"] is False
    assert result.evidence["postcondition_satisfied"] is True
    assert manager.cua.inspect_calls == [("conversation-a", 4321, 77, False)]

    replay = verifier.verify(
        "computer.cua_click", arguments,
        {"status": "completed", "data": delivered},
        connector=manager, action_id="cua_click", session_id="conversation-a",
    )
    assert replay.status == "unknown"
    assert "already consumed" in replay.reason


def test_cua_click_verifier_rejects_state_that_already_held_before_click():
    from chimera.action_verification import ActionVerifier

    expected = {"kind": "element_present", "role": "button", "label": "Save"}
    manager = _seed_expected_state_cua_manager(
        precondition_satisfied=True,
        fresh_snapshot=_expected_save_snapshot(),
    )
    arguments = {
        "session_id": "app-session", "window_id": 77,
        "snapshot_ref": "pre-click-ref", "element_token": "save-token",
        "expected_state": expected,
    }
    delivered = manager.cua_click(
        "app-session", "conversation-a", 77, "pre-click-ref",
        element_token="save-token", expected_state=expected,
    )
    result = ActionVerifier().verify(
        "computer.cua_click", arguments,
        {"status": "completed", "data": delivered},
        connector=manager, action_id="cua_click", session_id="conversation-a",
    )
    assert result.status == "failed"
    assert "already held before the click" in result.reason


def test_cua_click_verifier_keeps_mismatched_or_incomplete_post_state_unverified():
    from chimera.action_verification import ActionVerifier

    expected = {"kind": "element_present", "role": "dialog", "label": "Export"}
    for fresh_snapshot, expected_status in [
        (_expected_save_snapshot(), "failed"),
        (_expected_save_snapshot(status="degraded"), "unknown"),
        (_expected_save_snapshot(complete=False), "unknown"),
    ]:
        manager = _seed_expected_state_cua_manager(fresh_snapshot=fresh_snapshot)
        arguments = {
            "session_id": "app-session", "window_id": 77,
            "snapshot_ref": "pre-click-ref", "element_token": "save-token",
            "expected_state": expected,
        }
        delivered = manager.cua_click(
            "app-session", "conversation-a", 77, "pre-click-ref",
            element_token="save-token", expected_state=expected,
        )
        result = ActionVerifier().verify(
            "computer.cua_click", arguments,
            {"status": "completed", "data": delivered},
            connector=manager, action_id="cua_click", session_id="conversation-a",
        )
        assert result.status == expected_status


def test_cua_click_without_explicit_expected_state_remains_unknown():
    from chimera.action_verification import ActionVerifier

    expected = {"kind": "element_present", "role": "dialog", "label": "Export"}
    manager = _seed_expected_state_cua_manager(fresh_snapshot=_expected_save_snapshot())
    delivered = manager.cua_click(
        "app-session", "conversation-a", 77, "pre-click-ref",
        element_token="save-token",
    )
    assert delivered["status"] == "completed"
    assert "verification_receipt" not in delivered

    result = ActionVerifier().verify(
        "computer.cua_click",
        {
            "session_id": "app-session", "window_id": 77,
            "snapshot_ref": "pre-click-ref", "element_token": "save-token",
        },
        {"status": "completed", "data": delivered},
        connector=manager, action_id="cua_click", session_id="conversation-a",
    )
    assert result.status == "unknown"
    assert "expected-state receipt" in result.reason
    assert manager.cua.inspect_calls == []


def test_cua_click_receipt_is_bound_to_exact_expected_state_and_window():
    from chimera.action_verification import ActionVerifier

    expected = {"kind": "element_present", "role": "dialog", "label": "Export"}
    manager = _seed_expected_state_cua_manager(fresh_snapshot=_expected_save_snapshot())
    arguments = {
        "session_id": "app-session", "window_id": 77,
        "snapshot_ref": "pre-click-ref", "element_token": "save-token",
        "expected_state": expected,
    }
    delivered = manager.cua_click(
        "app-session", "conversation-a", 77, "pre-click-ref",
        element_token="save-token", expected_state=expected,
    )
    altered = {**arguments, "expected_state": {
        "kind": "element_present", "role": "dialog", "label": "Different Dialog",
    }}
    result = ActionVerifier().verify(
        "computer.cua_click", altered,
        {"status": "completed", "data": delivered},
        connector=manager, action_id="cua_click", session_id="conversation-a",
    )
    assert result.status == "unknown"
    assert "exact approved click request" in result.reason


def test_cua_drag_structured_background_refusal_is_parsed_from_tool_result_content():
    class StructuredRefusalDriver(FakeDriver):
        async def drag(self, request):
            self.drag_inputs.append(request.values)
            return SimpleNamespace(
                text="Background drag refused: UIA route unavailable.",
                images=[],
                structured_json=json.dumps({
                    "code": "background_unavailable",
                    "effect": "refused",
                    "escalation": {
                        "recommended": "foreground",
                        "reason": "the target requires a separate foreground gesture",
                    },
                }),
                is_error=True,
                error_code="background_unavailable",
                action=None,
                verification=None,
                degraded=False,
                raw_json="{}",
            )

    driver = StructuredRefusalDriver()
    backend = _backend(driver)
    try:
        state = backend.inspect_window(
            "conversation-a", 4321, 77, include_screenshot=True,
        )
        token = state["elements"][0]["element_token"]
        result = backend.draw_path(
            "conversation-a", 4321, 77, state["snapshot_ref"], token,
            [[[0.1, 0.1], [0.5, 0.5], [0.9, 0.9]]],
        )

        assert result["status"] == "background_unavailable"
        assert result["verified"] is False
        assert result["foreground_retry_available"] is True
        assert result["foreground_retry"] == "computer.cua_draw_path_foreground"
        assert result["segments_sent"] == 0
        assert result["retry_strokes"] == [[[0.1, 0.1], [0.5, 0.5], [0.9, 0.9]]]
        assert result["driver_error_code"] == "background_unavailable"
        assert "UIA route unavailable" in result["reason"]
        assert len(driver.drag_inputs) == 1
    finally:
        backend.close()

