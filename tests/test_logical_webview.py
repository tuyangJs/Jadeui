"""Tests for native logical WebView creation and asynchronous attachment."""

import ctypes
import unittest
from unittest.mock import Mock, patch

from jadeui import WebView, WebViewSettings, Window, WindowCreationError
from jadeui.core import DLLManager
from jadeui.core.types import (
    REQUEST_FAILED,
    REQUEST_SUCCEEDED,
    REQUEST_WAITING,
    STATE_CREATING,
    STATE_READY,
    WebViewBounds,
)

WINDOW_ID = 4
VIEW_ID = 9
ATTACH_REQUEST_ID = 2**33 + 1


class LogicalWebViewTests(unittest.TestCase):
    def setUp(self):
        self.manager = object.__new__(DLLManager)
        self.manager._init_instance("unused")
        self.native = self.manager.dll = Mock()
        self.manager._loaded = True
        self.manager._bind_object_functions()
        self.native.create_webview.return_value = VIEW_ID
        self.native.get_webview_parent_window_id.return_value = 0
        self.native.add_webview_to_window.return_value = ATTACH_REQUEST_ID
        self.window = object.__new__(Window)
        self.window.id = WINDOW_ID
        self.window.dll_manager = self.manager
        patcher = patch.object(Window, "_windows", {WINDOW_ID: self.window})
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_create_uses_native_defaults_or_explicit_settings_and_returns_view(self):
        self.assertEqual(
            self.native.create_webview.argtypes,
            [ctypes.c_char_p, ctypes.POINTER(WebViewSettings)],
        )
        self.assertIs(self.native.create_webview.restype, ctypes.c_uint32)
        placeholder = WebView.create(dll=self.manager)
        self.native.create_webview.assert_called_once_with(b"about:blank", None)
        self.assertEqual(placeholder.id, VIEW_ID)
        self.assertEqual(placeholder.parent_window_id, 0)
        self.assertIsNone(placeholder.window)
        self.native.create_webview.side_effect = self._create_with_settings

        view = WebView.create(
            "https://example.com/详情",
            settings=WebViewSettings(profile_name=b"preview", devtools=2, zoom_factor=1.25),
            dll=self.manager,
        )

        self.assertEqual(view.id, VIEW_ID)
        self.assertIs(view.dll_manager, self.manager)

    def _create_with_settings(self, url, options):
        self.assertEqual(url, "https://example.com/详情".encode())
        self.assertEqual(options._obj.struct_size, ctypes.sizeof(WebViewSettings))
        self.assertEqual(options._obj.profile_name, b"preview")
        self.assertEqual(options._obj.devtools, 2)
        self.assertEqual(options._obj.zoom_factor, 1.25)
        return VIEW_ID

    def test_create_reports_missing_export_and_rejected_creation(self):
        self.manager._available_functions.remove("create_webview")
        with self.assertRaisesRegex(WindowCreationError, "不支持 create_webview"):
            WebView.create(dll=self.manager)
        self.native.create_webview.assert_not_called()

        self.manager._available_functions.add("create_webview")
        self.native.create_webview.return_value = 0
        with patch.object(self.manager, "last_error", return_value=(-9, "bad settings")):
            with self.assertRaisesRegex(WindowCreationError, "create_webview.*bad settings"):
                WebView.create(dll=self.manager)

    def test_attaches_without_changing_python_owner_before_native_success(self):
        view = WebView.create(dll=self.manager)
        self.native.add_webview_to_window.side_effect = self._attach_with_bounds
        request = self.window.attach_webview(view, bounds=("50%", 0, "50%", "100%"))
        self.assertIs(self.native.add_webview_to_window.restype, ctypes.c_uint64)
        self.assertEqual(request.id, ATTACH_REQUEST_ID)
        self.assertIsNone(view.window)
        self.assertTrue(request.ok)

        states = iter((REQUEST_WAITING, REQUEST_SUCCEEDED))

        def read_result(request_id, out):
            self.assertEqual(request_id, ATTACH_REQUEST_ID)
            out._obj.state = next(states)
            if out._obj.state == REQUEST_SUCCEEDED:
                self.native.get_webview_parent_window_id.return_value = WINDOW_ID
            return 0

        self.native.get_request_result.side_effect = read_result
        self.assertEqual(request.poll(), (False, None))
        self.assertIsNone(view.window)
        self.assertEqual(request.wait(timeout=0), "")
        self.assertEqual(view.parent_window_id, WINDOW_ID)
        self.assertIs(view.window, self.window)
        self.native.release_request.assert_called_once_with(ATTACH_REQUEST_ID)

    def _attach_with_bounds(self, window_id, view_id, bounds):
        self.assertEqual((window_id, view_id), (WINDOW_ID, VIEW_ID))
        self.assertIsInstance(bounds._obj, WebViewBounds)
        self.assertEqual(bounds._obj.x, b"50%")
        self.assertEqual(bounds._obj.width, b"50%")
        self.assertEqual(bounds._obj.height, b"100%")
        return ATTACH_REQUEST_ID

    def test_attach_rejects_wrong_python_object_window_and_runtime(self):
        view = WebView.create(dll=self.manager)
        with self.assertRaises(TypeError):
            self.window.attach_webview(self.window)
        with self.assertRaises(TypeError):
            self.window.attach_webview(WINDOW_ID)

        self.window.id = None
        with self.assertRaisesRegex(WindowCreationError, "窗口尚未创建"):
            self.window.attach_webview(view)
        self.window.id = WINDOW_ID

        other = object.__new__(DLLManager)
        with self.assertRaisesRegex(ValueError, "同一个"):
            self.window.attach_webview(WebView(VIEW_ID, dll=other))

        self.manager._available_functions.remove("add_webview_to_window")
        with self.assertRaisesRegex(WindowCreationError, "不支持 add_webview_to_window"):
            self.window.attach_webview(view)
        self.native.add_webview_to_window.assert_not_called()

    def test_immediate_rejection_does_not_claim_attachment_or_prevent_retry(self):
        view = WebView.create(dll=self.manager)
        self.native.add_webview_to_window.side_effect = (0, ATTACH_REQUEST_ID)
        with patch.object(self.manager, "last_error", return_value=(-9, "wrong object type")):
            with self.assertRaisesRegex(WindowCreationError, "wrong object type"):
                self.window.attach_webview(view)
        self.assertIsNone(view.window)

        request = self.window.attach_webview(view)
        self.assertEqual(request.id, ATTACH_REQUEST_ID)
        self.native.add_webview_to_window.assert_called_with(WINDOW_ID, VIEW_ID, None)

    def test_asynchronous_failure_stays_failed_and_leaves_no_owner(self):
        view = WebView.create(dll=self.manager)
        request = self.window.attach_webview(view)

        def read_result(_request_id, out):
            out._obj.state = REQUEST_FAILED
            out._obj.error_code = -9
            return 0

        self.native.get_request_result.side_effect = read_result
        for _ in range(2):
            with self.assertRaisesRegex(RuntimeError, "request failed"):
                request.poll()
        self.assertIsNone(view.window)
        self.native.release_request.assert_called_once_with(ATTACH_REQUEST_ID)

    def test_view_creation_and_attachment_acceptance_do_not_mean_ready(self):
        view = WebView.create(dll=self.manager)

        def read_state(view_id, out):
            self.assertEqual(view_id, VIEW_ID)
            out._obj.state = STATE_CREATING
            return 0

        self.native.get_webview_state.side_effect = read_state
        self.assertTrue(self.window.attach_webview(view).ok)
        with self.assertRaises(TimeoutError):
            view.wait_ready(timeout=0)

        def read_ready(_view_id, out):
            out._obj.state = STATE_READY
            return 0

        self.native.get_webview_state.side_effect = read_ready
        self.assertEqual(view.wait_ready(timeout=0).state, STATE_READY)
