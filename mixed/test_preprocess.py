import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch

from preprocess import main, merge


class MergeTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.sample = Path(__file__).with_name("example.jsonl")
        self.output = self.root / "mix.jsonl"

    def test_keep_chat_order_ignore_key_order_and_repeat_seed(self):
        merge([self.sample, self.sample], self.output)
        rows = [json.loads(line) for line in self.output.read_text(encoding="utf-8").splitlines()]
        self.assertEqual(len(rows), 2)
        self.assertEqual({r["chat"][1]["content"] for r in rows}, {"5", "Taiwan"})
        other = self.root / "other.jsonl"
        merge([self.sample, self.sample], other)
        self.assertEqual(other.read_bytes(), self.output.read_bytes())
        with self.assertRaises(FileExistsError):
            merge([self.sample], self.output)

    def test_validate_even_after_limit_without_partial_output(self):
        bad = self.root / "bad.jsonl"
        for line in ('{"chat": []}', '{"chat":[{"role":"user"}]}', 'invalid'):
            bad.write_text("\n" + line)
            with self.assertRaisesRegex(ValueError, "bad.jsonl:2"):
                merge([self.sample, bad], self.output, limit=1)
            self.assertFalse(self.output.exists())

    def test_no_inputs(self):
        with self.assertRaisesRegex(ValueError, "No JSONL"):
            merge([], self.output)

    def test_local_run_and_explicit_private_upload(self):
        hub = Mock()
        with patch.dict("sys.modules", {"datasets": hub}):
            main(["--input", str(self.sample), "--output", str(self.output), "--limit", "1"])
            hub.load_dataset.assert_not_called()
            self.assertEqual(len(self.output.read_text(encoding="utf-8").splitlines()), 1)
            main(["test-owner/sample", "--input", str(self.output)])
            hub.load_dataset.return_value.push_to_hub.assert_called_once_with("test-owner/sample", private=True)
