import tempfile
import unittest
from pathlib import Path
from zipfile import ZipFile

from reportlab.pdfgen.canvas import Canvas

from chimera.action_verification import ActionVerifier
from chimera.agent_runtime import AgentRuntime, AgentSessionStore
from chimera.documents import create_docx
from chimera.tools import WorkspaceTools


class DocumentReading(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.tools = WorkspaceTools(self.root, self.root / "out")
        self.word = self.root / "notes.docx"
        create_docx(self.word, title="Parts", content="Servo ₹145\nप्रवेश")

    def read(self, path="notes.docx", **args):
        request = dict(path=path, **args)
        result = self.tools.run("read_document", request)
        self.assertEqual(result.status, "completed", result.error)
        self.assertEqual(self.verify(request, result.data).status, "verified")
        return result.data

    def verify(self, args, data):
        return ActionVerifier().verify("workspace.read_document", args,
            {"status": "completed", "data": data}, workspace=self.root)

    def test_word_slices_preserve_unicode_and_detect_changes(self):
        start = self.read(limit=8)
        rest = self.read(offset=start["next_offset"], expected_sha256=start["sha256"])
        self.assertIsNone(rest["next_offset"])
        text = start["text"] + rest["text"]
        self.assertIn("Servo ₹145", text)
        self.assertIn("प्रवेश", text)
        self.assertEqual(self.verify({"path": "notes.docx", "limit": 8},
                                     {**start, "text": "forged"}).status, "failed")
        self.word.unlink()
        create_docx(self.word, title="Changed", content="New")
        changed = self.tools.run("read_document", {"path": "notes.docx", "offset": 8,
                                                  "expected_sha256": start["sha256"]})
        self.assertEqual(changed.status, "failed")
        self.assertIn("changed", changed.error)

    def test_pdf_text_layer_and_no_text(self):
        pdf = Canvas(str(self.root / "manual.pdf"))
        pdf.drawString(50, 700, "first page")
        pdf.showPage()
        pdf.rect(20, 20, 40, 50)
        pdf.showPage()
        pdf.save()
        first = self.read("manual.pdf", limit=3)
        self.assertIsNone(first["next_page"])
        last = self.read("manual.pdf", offset=first["next_offset"])
        self.assertEqual(last["next_page"], 2)
        second = self.read("manual.pdf", page=2, expected_sha256=first["sha256"])
        self.assertFalse(second["has_text"])
        self.assertIsNone(second["next_page"])

    def test_reject_bad_inputs_and_traversal(self):
        (self.root / "bad.pdf").write_bytes(b"bad pdf")
        with ZipFile(self.root / "bad.docx", "w") as package:
            package.writestr("word/document.xml", b"<!DOCTYPE a><a/>")
        for args in ({"page": 2}, {"offset": -1}, {"limit": True}, {"limit": 6001},
                     {"path": "../notes.docx"}, {"path": "bad.pdf"}, {"path": "bad.docx"}):
            result = self.tools.run("read_document", {"path": "notes.docx", **args})
            self.assertEqual(result.status, "failed", args)

    def test_plan_mode_inspection_is_read_only(self):
        class Reader:
            def decide(self, messages, catalog, **kwargs):
                if any(m.role == "tool" for m in messages):
                    return {"type": "message", "content": "Read notes"}
                return {"type": "tool_call", "tool": "workspace.read_document",
                        "arguments": {"path": "notes.docx"}}

        store = AgentSessionStore(self.root / "agent.db")
        runtime = AgentRuntime(store, Reader())
        sid = runtime.create_session(self.root, mode="plan")
        result = runtime.send(sid, "Read notes.docx")
        self.assertEqual(result["status"], "completed", result)
        self.assertIsNone(store.pending_tool(sid))
        self.assertTrue(any("Servo" in m.content for m in store.messages(sid)
                            if m.role == "tool"))
