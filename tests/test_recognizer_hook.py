import unittest

from helpers import GatewayFixture
from maske.recognizers import ADDRESS, EMAIL, Entity


class RecognizerExtension:
    """Minimal extension exposing only the optional ``recognize`` hook."""

    def __init__(self, recognize):
        self.recognize_hook = recognize

    def recognize(self, text):
        return self.recognize_hook(text)


def secret_entity(text, start, score=0.9):
    return Entity(ADDRESS, start, start + len(text), text, score)


class RecognizerHookTest(unittest.TestCase):
    def make_gateway(self, extension):
        return GatewayFixture(extensions=[extension])

    def test_hook_entities_are_masked_upstream_and_restored_downstream(self):
        secret = "Aylin Yilmaz"

        def recognize(text):
            start = text.find(secret)
            return [secret_entity(secret, start)] if start >= 0 else []

        gateway = self.make_gateway(RecognizerExtension(recognize))
        try:
            status, _, body = gateway.chat(f"contact {secret} please")
            self.assertEqual(status, 200)
            upstream_text = gateway.openai_received[-1]["body"]["messages"][-1]["content"]
            self.assertNotIn(secret, upstream_text)
            self.assertIn("<ADDRESS_1>", upstream_text)
            self.assertIn(secret, body["choices"][0]["message"]["content"])
        finally:
            gateway.close()

    def test_hook_entity_overlapping_builtin_keeps_higher_score(self):
        # "Aylin Yilmaz" is a built-in PERSON candidate with score 0.6; the hook
        # candidate scores 0.9 and must win the overlap.
        secret = "Aylin Yilmaz"

        def recognize(text):
            start = text.find(secret)
            return [secret_entity(secret, start)] if start >= 0 else []

        gateway = self.make_gateway(RecognizerExtension(recognize))
        try:
            status, headers, body = gateway.chat(f"contact {secret} please")
            self.assertEqual(status, 200)
            self.assertIn("ADDRESS=1", headers.get("X-Gateway-Entities", ""))
            self.assertNotIn("PERSON=1", headers.get("X-Gateway-Entities", ""))
            upstream_text = gateway.openai_received[-1]["body"]["messages"][-1]["content"]
            self.assertNotIn(secret, upstream_text)
            self.assertIn(secret, body["choices"][0]["message"]["content"])
        finally:
            gateway.close()

    def test_hook_raising_fails_closed_with_503_and_upstream_not_called(self):
        def recognize(_text):
            raise RuntimeError("private exception text")

        gateway = self.make_gateway(RecognizerExtension(recognize))
        try:
            status, _, body = gateway.chat("hello")
            self.assertEqual(status, 503)
            self.assertEqual(body["error"]["type"], "extension_error")
            self.assertEqual(body["error"]["code"], "recognizer_error")
            self.assertNotIn("private exception text", str(body))
            self.assertEqual(gateway.openai_received, [])
            self.assertEqual(gateway.openai_received, [])
        finally:
            gateway.close()

    def test_hook_returning_non_list_fails_closed_with_503(self):
        gateway = self.make_gateway(RecognizerExtension(lambda _text: "not a list"))
        try:
            status, _, body = gateway.chat("hello")
            self.assertEqual(status, 503)
            self.assertEqual(body["error"]["type"], "extension_error")
            self.assertEqual(body["error"]["code"], "recognizer_error")
            self.assertEqual(gateway.openai_received, [])
        finally:
            gateway.close()

    def test_hook_returning_unknown_type_fails_closed_with_503(self):
        bad = Entity("SECRET", 0, 4, "abcd", 0.9)
        gateway = self.make_gateway(RecognizerExtension(lambda _text: [bad]))
        try:
            status, _, body = gateway.chat("hello")
            self.assertEqual(status, 503)
            self.assertEqual(body["error"]["type"], "extension_error")
            self.assertEqual(body["error"]["code"], "recognizer_error")
            self.assertEqual(gateway.openai_received, [])
        finally:
            gateway.close()

    def test_extension_without_hook_works_as_before(self):
        class PlainExtension:
            pass

        gateway = self.make_gateway(PlainExtension())
        try:
            status, _, body = gateway.chat("hello")
            self.assertEqual(status, 200)
            self.assertEqual(body["choices"][0]["message"]["content"], "Echo: hello")
            self.assertEqual(gateway.openai_received[-1]["body"]["messages"][-1]["content"], "hello")
        finally:
            gateway.close()

    def test_builtin_detection_still_works_alongside_hook(self):
        def recognize(text):
            start = text.find("Aylin Yilmaz")
            return [secret_entity("Aylin Yilmaz", start)] if start >= 0 else []

        gateway = self.make_gateway(RecognizerExtension(recognize))
        try:
            status, _, body = gateway.chat("mail me at ali@example.com")
            self.assertEqual(status, 200)
            upstream_text = gateway.openai_received[-1]["body"]["messages"][-1]["content"]
            self.assertNotIn("ali@example.com", upstream_text)
            self.assertIn("<EMAIL_1>", upstream_text)
            self.assertIn("ali@example.com", body["choices"][0]["message"]["content"])
        finally:
            gateway.close()


    def test_hook_entities_are_masked_in_the_stored_log(self):
        secret = "Aylin Yilmaz"

        def recognize(text):
            start = text.find(secret)
            return [secret_entity(secret, start)] if start >= 0 else []

        gateway = self.make_gateway(RecognizerExtension(recognize))
        try:
            status, _, _ = gateway.chat(f"contact {secret} please")
            self.assertEqual(status, 200)
            gateway.storage.flush()
            row = gateway.storage.rows()[-1]
            self.assertNotIn(secret, str(row))
        finally:
            gateway.close()

if __name__ == "__main__":
    unittest.main()