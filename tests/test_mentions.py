from __future__ import annotations

import unittest

from agent_swarm.mentions import parse_leading_mentions, validate_member_name


class MentionTests(unittest.TestCase):
    def test_only_leading_known_mentions_trigger(self) -> None:
        roster = ["coordinator", "coder", "reviewer"]
        self.assertEqual(
            parse_leading_mentions(
                "@coder @reviewer: please check @dataclass and a@b.com", known_names=roster
            ),
            ("coder", "reviewer"),
        )
        # Mid-sentence @coder must NOT trigger a wakeup.
        self.assertEqual(
            parse_leading_mentions(
                "I finished reviewing what @coder wrote and added @dataclass", known_names=roster
            ),
            (),
        )
        # Unknown leading @token stops leading scan.
        self.assertEqual(
            parse_leading_mentions("@dataclass @coder should not match", known_names=roster),
            (),
        )
        # Explicit --to combines with leading mentions without duplicates.
        self.assertEqual(
            parse_leading_mentions(
                "@coder done", known_names=roster, explicit_to=["reviewer,coder"]
            ),
            ("reviewer", "coder"),
        )

    def test_validate_member_name(self) -> None:
        self.assertEqual(validate_member_name("coder-1"), "coder-1")
        with self.assertRaises(ValueError):
            validate_member_name("all")
        with self.assertRaises(ValueError):
            validate_member_name("coordinator")
        self.assertEqual(validate_member_name("coordinator", allow_coordinator=True), "coordinator")


if __name__ == "__main__":
    unittest.main()
