"""#585: shared claim deserialization must reject fractional resource numbers."""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from chain.shared_authority import ClaimRecord, RefStoreError, ResourceIdentity  # noqa: E402


class FractionalResourceNumberTest(unittest.TestCase):
    def test_resource_identity_deserialization_rejects_fractional_number(self) -> None:
        with self.assertRaisesRegex(ValueError, "positive integer"):
            ResourceIdentity.from_dict(
                {"repository": "owner/repo", "kind": "issue", "number": 1.9}
            )

    def test_claim_record_deserialization_rejects_fractional_number(self) -> None:
        record = {
            "schema_version": 1,
            "resource": {"repository": "owner/repo", "kind": "issue", "number": 1.9},
            "claim_id_utc_ms": 1,
            "generation": "generation",
            "run_id": "run",
            "environment_id": "environment",
            "lifecycle": "claimed",
        }

        with self.assertRaisesRegex(RefStoreError, "malformed shared claim record"):
            ClaimRecord.from_dict(record)

    def test_integer_resource_number_is_preserved(self) -> None:
        identity = ResourceIdentity.from_dict(
            {"repository": "owner/repo", "kind": "issue", "number": 1}
        )

        self.assertEqual(identity.number, 1)


if __name__ == "__main__":
    unittest.main()
