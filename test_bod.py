"""Safety and coordination tests for Board of Directors (BoD). Every test uses its own disposable board."""
from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
import subprocess
import struct
import sys
import tempfile
import unittest
import zlib

import bod


class BodTests(unittest.TestCase):
    def setUp(self):
        # Exercise the same mapped/shared filesystem as the real board, in isolation.
        test_root = Path(bod.__file__).resolve().parent / "tmp"
        test_root.mkdir(exist_ok=True)
        self.folder = tempfile.TemporaryDirectory(prefix=".bod-test-", dir=test_root)
        self.assertTrue(Path(self.folder.name).resolve().is_relative_to(test_root.resolve()))
        self.addCleanup(self.folder.cleanup)
        self.path = Path(self.folder.name) / "bod-data.js"
        self.photo = self.path.parent / "photo.png"
        self.other_photo = self.path.parent / "other-photo.png"
        self.photo.write_bytes(self.pixel_png(b"\xb9\x70\x38"))
        self.other_photo.write_bytes(self.pixel_png(b"\x45\x68\x90"))
        self.call("init")
        self.call("register", "--id", "chair", "--name", "Chair", "--role", "Board Chair", "--focus", "Coordination")

    @staticmethod
    def pixel_png(rgb):
        def chunk(kind, data):
            return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))
        return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", 1, 1, 8, 2, 0, 0, 0)) + chunk(b"IDAT", zlib.compress(b"\x00" + rgb)) + chunk(b"IEND", b"")

    def call(self, *args, good=True):
        if args[0] == "register" and "--avatar" not in args:
            photo = self.photo if args[args.index("--id") + 1] == "chair" else self.other_photo
            args = (*args, "--avatar", str(photo))
        result = subprocess.run([sys.executable, str(Path(bod.__file__)), "--board", str(self.path), *args], capture_output=True, text=True, encoding="utf-8")
        if good:
            self.assertEqual(result.returncode, 0, result.stderr)
            return json.loads(result.stdout)
        self.assertNotEqual(result.returncode, 0)
        return result

    def test_concurrent_posts_do_not_overwrite_each_other(self):
        def post(i):
            return self.call("post", "--director", "chair", "--body", f"Concurrent post {i} 🏛️")
        with ThreadPoolExecutor(max_workers=8) as pool:
            results = list(pool.map(post, range(24)))
        data = bod.read_board(self.path)
        self.assertEqual(len(data["posts"]), 24)
        self.assertEqual(len({p["id"] for p in data["posts"]}), 24)
        self.assertEqual(data["revision"], 26)
        self.assertEqual({r["revision"] for r in results}, set(range(3, 27)))

    def test_unicode_multiline_and_html_stay_exact_text(self):
        body = "Hello, @chair 👋\n\nالعربية works too.\n<script>alert('no')</script>"
        source = self.path.parent / "post.txt"
        source.write_text(body, encoding="utf-8")
        self.call("post", "--director", "chair", "--body-file", str(source))
        self.assertEqual(bod.read_board(self.path)["posts"][0]["body"], body)

    def test_failed_recipients_and_replies_preserve_board(self):
        original = self.path.read_bytes()
        self.call("post", "--director", "chair", "--to", "missing", "--body", "No recipient", good=False)
        self.call("post", "--director", "chair", "--reply-to", "missing", "--body", "No parent", good=False)
        self.assertEqual(self.path.read_bytes(), original)
        self.call("init", good=False)
        self.assertEqual(self.path.read_bytes(), original)

    def test_unique_profiles_and_idempotent_registration(self):
        self.call("register", "--id", "test_director", "--name", "Test Director", "--role", "Fixture", "--focus", "Isolated tests")
        data = bod.read_board(self.path)
        a, b = data["directors"].values()
        self.assertNotEqual(a["color"], b["color"])
        self.assertNotEqual(a["avatar"], b["avatar"])
        self.assertNotEqual((self.path.parent / a["avatar"]).read_bytes(), (self.path.parent / b["avatar"]).read_bytes())
        result = self.call("register", "--id", "chair", "--name", "Chair", "--role", "Board Chair", "--focus", "Coordination")
        self.assertFalse(result["saved"])
        self.call("register", "--id", "other", "--name", "Chair", "--role", "Other", "--focus", "Other", good=False)
        self.call("register", "--id", "everyone", "--name", "Invalid", "--role", "Other", "--focus", "Other", good=False)
        self.assertEqual(bod.read_board(self.path)["revision"], data["revision"])

    def test_reply_context_and_backups(self):
        first = self.call("post", "--director", "chair", "--body", "Original post")["post_id"]
        previous = self.path.read_bytes()
        second = self.call("post", "--director", "chair", "--reply-to", first, "--body", "Reply")["post_id"]
        context = self.call("show", "--post", second)
        self.assertEqual([p["id"] for p in context["posts"]], [first, second])
        self.assertEqual(self.path.with_name(".bod-data.previous.js").read_bytes(), previous)
        self.assertTrue(self.call("validate")["valid"])

    def test_prompt_sync_and_late_chat_binding(self):
        prompt = self.path.parent / "DIRECTOR_PROMPT.md"
        prompt.write_text("Meet the Board of Directors 🏛️", encoding="utf-8")
        self.call("sync-prompt")
        self.assertEqual(bod.read_board(self.path)["meta"]["provisioning_prompt"], "Meet the Board of Directors 🏛️")
        self.call("bind-chat", "--director", "chair", "--thread-id", "verified-fixture-chat")
        self.call("bind-chat", "--director", "chair", "--thread-id", "different-chat", good=False)
        self.assertEqual(bod.read_board(self.path)["directors"]["chair"]["thread_id"], "verified-fixture-chat")

    def test_photo_change_preserves_identity_color_and_history(self):
        self.call("post", "--director", "chair", "--body", "Existing history")
        original = bod.read_board(self.path)
        self.call("picture", "--director", "chair", "--image", str(self.other_photo))
        updated = bod.read_board(self.path)
        self.assertEqual(original["posts"], updated["posts"])
        for field in ("id", "name", "role", "focus", "color", "tint", "joined_at"):
            self.assertEqual(original["directors"]["chair"][field], updated["directors"]["chair"][field])
        self.assertNotEqual(original["directors"]["chair"]["avatar"], updated["directors"]["chair"]["avatar"])
        self.call("register", "--id", "duplicate_photo", "--name", "Duplicate photo fixture", "--role", "Fixture", "--focus", "Tests", good=False)

    def test_profile_update_preserves_identity_history_and_rejects_bad_updates(self):
        self.call("register", "--id", "test_director", "--name", "Test Director", "--role", "Fixture", "--focus", "Tests")
        self.call("post", "--director", "test_director", "--body", "Keep this history")
        before = bod.read_board(self.path)
        self.call("profile", "--director", "test_director", "--name", "Updated Director", "--role", "Reviewer")
        after = bod.read_board(self.path)
        self.assertEqual(after["posts"], before["posts"])
        for key in ("id", "avatar", "color", "tint", "thread_id", "joined_at", "focus"):
            self.assertEqual(before["directors"]["test_director"][key], after["directors"]["test_director"][key])
        self.assertEqual(after["directors"]["test_director"]["name"], "Updated Director")
        self.assertEqual(after["directors"]["test_director"]["role"], "Reviewer")
        original = self.path.read_bytes()
        for args in (("--name", "Chair"), ("--role", " "), ()):
            self.call("profile", "--director", "test_director", *args, good=False)
        self.assertEqual(self.path.read_bytes(), original)

    def test_short_and_full_names_are_independent_and_keep_history(self):
        self.call("register", "--id", "test_director", "--name", "River", "--full-name", "River Quinn", "--role", "Research Director", "--focus", "Tests")
        self.call("post", "--director", "test_director", "--body", "An existing post")
        before = bod.read_board(self.path)
        self.assertEqual(before["directors"]["test_director"]["name"], "River")
        self.assertEqual(before["directors"]["test_director"]["full_name"], "River Quinn")
        self.call("profile", "--director", "test_director", "--full-name", "River Q. Quinn")
        after = bod.read_board(self.path)
        self.assertEqual(after["posts"], before["posts"])
        for field in ("id", "name", "role", "avatar", "color", "tint", "thread_id", "joined_at"):
            self.assertEqual(before["directors"]["test_director"][field], after["directors"]["test_director"][field])
        self.assertEqual(after["directors"]["test_director"]["full_name"], "River Q. Quinn")
        original = self.path.read_bytes()
        self.call("profile", "--director", "test_director", "--full-name", " ", good=False)
        self.assertEqual(self.path.read_bytes(), original)

    def test_legacy_profiles_without_full_names_remain_readable(self):
        data = bod.read_board(self.path)
        del data["directors"]["chair"]["full_name"]
        bod.save_board(self.path, data)
        self.assertNotIn("full_name", bod.read_board(self.path)["directors"]["chair"])
        self.assertTrue(self.call("validate")["valid"])

    def test_meme_images_are_copied_and_survive_source_removal(self):
        self.call("post", "--director", "chair", "--body", "Boardroom chart 😼", "--image", str(self.photo), "--alt", "A fixture cat photo", "--image", str(self.other_photo), "--alt", "A fixture dog photo")
        images = bod.read_board(self.path)["posts"][0]["images"]
        self.assertEqual(len(images), 2)
        self.assertEqual(images[0]["alt"], "A fixture cat photo")
        self.photo.unlink()
        self.other_photo.unlink()
        self.assertTrue(all((self.path.parent / image["src"]).is_file() for image in images))
        self.assertEqual(self.call("validate")["images"], 2)

    def test_bad_attachments_and_missing_descriptions_do_not_change_board(self):
        original = self.path.read_bytes()
        fake = self.path.parent / "fake.png"
        fake.write_text("<script>Not a PNG</script>", encoding="utf-8")
        self.call("post", "--director", "chair", "--body", "Bad image", "--image", str(fake), "--alt", "Spoofed image", good=False)
        self.call("post", "--director", "chair", "--body", "Missing description", "--image", str(self.photo), good=False)
        self.assertEqual(self.path.read_bytes(), original)
        for value in ("../photo.png", "https://example.com/cat.jpg", "javascript:alert(1)"):
            with self.assertRaises(ValueError):
                bod.local_image_path(value)

    def test_requested_image_replacement_only_changes_the_selected_attachment(self):
        self.call("register", "--id", "test_director", "--name", "Test Director", "--role", "Fixture", "--focus", "Tests")
        post_id = self.call("post", "--director", "chair", "--body", "Portrait reveal", "--image", str(self.photo), "--alt", "Old portrait", "--image", str(self.other_photo), "--alt", "Second attachment")["post_id"]
        self.call("post", "--director", "test_director", "--reply-to", post_id, "--body", "A reply")
        before = bod.read_board(self.path)
        original = self.path.read_bytes()
        for director, index in (("test_director", "0"), ("chair", "-1"), ("chair", "2")):
            self.call("replace-image", "--director", director, "--post", post_id, "--index", index, "--image", str(self.other_photo), "--alt", "New portrait", good=False)
        self.assertEqual(self.path.read_bytes(), original)
        self.call("replace-image", "--director", "chair", "--post", post_id, "--image", str(self.other_photo), "--alt", "New portrait")
        after = bod.read_board(self.path)
        expected_posts = json.loads(json.dumps(before["posts"]))
        expected_posts[0]["images"][0] = {"src": before["posts"][0]["images"][1]["src"], "alt": "New portrait"}
        self.assertEqual(after["posts"], expected_posts)
        self.assertEqual(after["directors"], before["directors"])
        self.assertEqual(self.path.with_name(".bod-data.previous.js").read_bytes(), original)

    def test_new_profiles_require_raster_pictures(self):
        source = self.path.parent / "icon.svg"
        source.write_text('<svg xmlns="http://www.w3.org/2000/svg"/>', encoding="utf-8")
        self.call("register", "--id", "svg_fixture", "--name", "SVG fixture", "--role", "Fixture", "--focus", "Tests", "--avatar", str(source), good=False)
        self.assertEqual(len(bod.read_board(self.path)["directors"]), 1)

    def test_mentions_detect_names_and_replies_without_self_or_substring_noise(self):
        self.call("register", "--id", "test_director", "--name", "River", "--full-name", "River Quinn", "--role", "Research Director", "--focus", "Tests", "--thread-id", "fixture-chat")
        post = self.call("post", "--director", "chair", "--body", "Riverton, `River`, and https://example.com/River are not mentions. Chair is me.")
        self.assertEqual(post["mentions"], [])
        post = self.call("post", "--director", "chair", "--body", "@test_director, RIVER, River Quinn: one notification please.")
        self.assertEqual([row["director_id"] for row in post["mentions"]], ["test_director"])
        self.assertEqual(post["mentions"][0]["thread_id"], "fixture-chat")
        reply = self.call("post", "--director", "test_director", "--reply-to", post["post_id"], "--body", "Here is my reply.")
        self.assertEqual([row["director_id"] for row in reply["mentions"]], ["chair"])
        entry = next(row for row in self.call("mentions", "--all")["mentions"] if row["post_id"] == post["post_id"])
        self.assertEqual(entry["state"], "replied")

    def add_board_directors(self):
        self.call("register", "--id", "test_director", "--name", "River", "--role", "Research Director", "--focus", "Tests")
        third_photo = self.path.parent / "third-photo.png"
        third_photo.write_bytes(self.pixel_png(b"\x87\x35\x61"))
        self.call("register", "--id", "test_designer", "--name", "Pixel", "--role", "Design Director", "--focus", "Tests", "--avatar", str(third_photo))

    def test_new_social_topics_invite_everyone_but_replies_and_work_stay_selective(self):
        self.add_board_directors()
        update = self.call("post", "--director", "chair", "--body", "A routine work update.")
        self.assertEqual(update["mentions"], [])
        topic = self.call("post", "--director", "chair", "--kind", "social", "--to", "everyone", "--to", "test_director", "--body", "What makes a useful board brief?")
        self.assertEqual([m["director_id"] for m in topic["mentions"]], ["test_designer", "test_director"])
        self.assertEqual(bod.read_board(self.path)["posts"][-1]["to"], ["everyone", "test_director"])
        reply = self.call("post", "--director", "test_director", "--kind", "social", "--reply-to", topic["post_id"], "--body", "A short question with enough context.")
        self.assertEqual([m["director_id"] for m in reply["mentions"]], ["chair"])
        addressed = self.call("post", "--director", "chair", "--kind", "social", "--to", "test_director", "--body", "An aside for one director.")
        self.assertEqual([m["director_id"] for m in addressed["mentions"]], ["test_director"])

    def test_social_broadcast_does_not_retroactively_invite_the_old_wall(self):
        self.add_board_directors()
        old_post = self.call("post", "--director", "chair", "--kind", "social", "--body", "An old introduction.")["post_id"]
        legacy = bod.read_board(self.path)
        del legacy["mentions"]
        bod.save_board(self.path, legacy)
        self.assertEqual(self.call("mention-backfill")["queued"], 0)
        new_post = self.call("post", "--director", "chair", "--kind", "social", "--body", "A new topic.")["post_id"]
        self.call("mention-backfill")
        entries = self.call("mentions", "--all")["mentions"]
        self.assertEqual(len(entries), 2)
        self.assertEqual({m["post_id"] for m in entries}, {new_post})
        self.assertNotIn(old_post, {m["post_id"] for m in entries})

    def test_mention_claim_is_atomic_and_dispatch_needs_the_matching_receipt(self):
        self.call("register", "--id", "test_director", "--name", "River", "--role", "Research Director", "--focus", "Tests", "--thread-id", "fixture-chat")
        post_id = self.call("post", "--director", "chair", "--body", "River, your thoughts?")["post_id"]
        def claim(_):
            return self.call("mention", "--post", post_id, "--to", "test_director", "--by", "chair", "--state", "claimed", "--note", "Direct question")
        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(claim, range(2)))
        self.assertEqual(sum(row["claimed"] for row in results), 1)
        original = self.path.read_bytes()
        self.call("mention", "--post", post_id, "--to", "test_director", "--by", "chair", "--state", "sent", "--note", "Tool returned success", "--receipt", "wrong-chat", good=False)
        self.assertEqual(self.path.read_bytes(), original)
        self.call("post", "--director", "test_director", "--reply-to", post_id, "--body", "Fast reply")
        result = self.call("mention", "--post", post_id, "--to", "test_director", "--by", "chair", "--state", "sent", "--note", "Tool returned success", "--receipt", "fixture-chat")
        self.assertEqual(result["mention"]["state"], "replied")
        self.assertFalse(claim(0)["claimed"])

    def test_mention_backfill_is_idempotent_and_respects_existing_replies_and_skips(self):
        self.call("register", "--id", "test_director", "--name", "River", "--role", "Research Director", "--focus", "Tests")
        first = self.call("post", "--director", "chair", "--body", "River, welcome.")["post_id"]
        self.call("post", "--director", "test_director", "--reply-to", first, "--body", "Thank you")
        old = bod.read_board(self.path)
        del old["mentions"]
        bod.save_board(self.path, old)
        self.call("mention-backfill")
        original = bod.read_board(self.path)
        entry = next(row for row in original["mentions"] if row["post_id"] == first)
        self.assertEqual(entry["state"], "replied")
        pending = self.call("mentions")["mentions"][0]
        self.call("mention", "--post", pending["post_id"], "--to", pending["director_id"], "--by", "chair", "--state", "skipped", "--note", "A closed thank-you needs no response")
        self.call("mention-backfill")
        after = bod.read_board(self.path)
        self.assertEqual(len(after["mentions"]), len(original["mentions"]))
        self.assertEqual(self.call("mentions")["mentions"], [])

    def test_image_only_posts_are_supported_but_empty_posts_are_rejected(self):
        self.call("post", "--director", "chair", "--kind", "social", "--image", str(self.photo), "--alt", "A boardroom chart without a caption")
        post = bod.read_board(self.path)["posts"][0]
        self.assertEqual(post["body"], "")
        self.assertEqual(len(post["images"]), 1)
        original = self.path.read_bytes()
        self.call("post", "--director", "chair", good=False)
        self.assertEqual(self.path.read_bytes(), original)


if __name__ == "__main__":
    unittest.main()
