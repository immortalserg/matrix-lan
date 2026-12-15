"""Bridge log lines keep their meaning; only credential values are masked."""
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "services" / "bridges"))
from manager import redact_line


def redact(text):
    return redact_line(text.encode())


class LogRedactionTests(unittest.TestCase):
    def test_database_url_password_is_masked(self):
        line = redact("connecting to postgres://matrix_lan:s3cretpass@db:5432/matrix_lan?sslmode=disable")
        self.assertNotIn("s3cretpass", line)
        self.assertIn("postgres://matrix_lan:[REDACTED]@db:5432/matrix_lan", line)

    def test_bearer_token_is_masked(self):
        line = redact("request failed: Authorization: Bearer abcdef0123456789xyz status=401")
        self.assertNotIn("abcdef0123456789xyz", line)
        self.assertIn("status=401", line)

    def test_key_value_credentials_are_masked(self):
        for text, secret in (
            ('{"access_token":"syt_abcdef123456"}', "syt_abcdef123456"),
            ("as_token=0123456789abcdef", "0123456789abcdef"),
            ("shared_secret: hunter2hunter2", "hunter2hunter2"),
            ("api_hash = 0123456789abcdef0123456789abcdef", "0123456789abcdef0123456789abcdef"),
            ("password=correct-horse", "correct-horse"),
        ):
            with self.subTest(text=text):
                line = redact(text)
                self.assertNotIn(secret, line)
                self.assertIn("[REDACTED]", line)

    def test_diagnostic_lines_are_kept_whole(self):
        for text in (
            "Syncing portal for chat 120363025@g.us with mxc://example.org/abc123",
            "Received session expired event for login 4912345",
            "Handling QR code scan request",
            "Failed to check password policy: timeout after 5s",
            "Uploaded 3 tokens to the pool",
            "Login code requested",
        ):
            with self.subTest(text=text):
                self.assertEqual(redact(text), text)


if __name__ == "__main__":
    unittest.main()
