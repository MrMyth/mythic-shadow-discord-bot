# tests/test_localization_load_error.py
"""Regression: localization error template name (_LOAD_ERROR_TEMPLAGES vs _LOAD_ERROR_TEMPLATES)."""
from __future__ import annotations

import io
import unittest
from contextlib import redirect_stdout
from unittest.mock import patch

import modules_utils.core.localization as localization


class LoadStringsErrorTests(unittest.TestCase):
    def test_load_failure_uses_error_template_and_attempts_ru_fallback(self):
        calls = []

        def _boom(path):
            calls.append(path)
            raise ValueError("boom")

        old_cache = localization._STRINGS_CACHE
        cache_during = None
        try:
            localization._STRINGS_CACHE = {}
            buf = io.StringIO()
            with (
                patch.object(localization, "_read_strings", side_effect=_boom),
                redirect_stdout(buf),
            ):
                result = localization.load_strings("en")
            cache_during = localization._STRINGS_CACHE
        finally:
            localization._STRINGS_CACHE = old_cache

        # no NameError; error template printed; ru fallback attempted; empty cache
        out = buf.getvalue()
        self.assertTrue(out.strip(), "expected error message printed")
        self.assertEqual(result, {})
        self.assertEqual(cache_during, {})
        self.assertTrue(any("strings_en" in c or "strings_en.json" in c for c in calls))
        self.assertTrue(any("strings_ru" in c or "strings_ru.json" in c for c in calls))

    def test_load_failure_ru_then_fallback_ru_no_nameerror(self):
        def _boom(path):
            raise ValueError("boom")

        old_cache = localization._STRINGS_CACHE
        try:
            localization._STRINGS_CACHE = {}
            buf = io.StringIO()
            with (
                patch.object(localization, "_read_strings", side_effect=_boom),
                redirect_stdout(buf),
            ):
                result = localization.load_strings("ru")
        finally:
            localization._STRINGS_CACHE = old_cache

        self.assertEqual(result, {})
        self.assertTrue(buf.getvalue().strip())

    def test_load_error_templates_table_name(self):
        self.assertTrue(hasattr(localization, "_LOAD_ERROR_TEMPLATES"))
        self.assertFalse(hasattr(localization, "_LOAD_ERROR_TEMPLAGES"))
        self.assertIn("ru", localization._LOAD_ERROR_TEMPLATES)
        self.assertIn("en", localization._LOAD_ERROR_TEMPLATES)


if __name__ == "__main__":
    unittest.main()
