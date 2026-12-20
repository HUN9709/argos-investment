"""The proposal adapter never chooses direction, quantity, permission or a broker."""
import unittest

if __package__:
    from .baseline import intent_v2
else:
    from baseline import intent_v2


class IntentContractTests(unittest.TestCase):
    def test_legacy_conversion_is_unambiguous_idempotent_and_non_mutating(self):
        for legacy, bps, expected in (("keep", None, "KEEP"), ("missing", None, "ABSTAIN"),
                                      ("target", 500, "INCREASE_TO"), ("target", 0, "EXIT")):
            with self.subTest(legacy=legacy, bps=bps):
                previous = dict(intent=legacy, target_bps=bps, reason="기존 판단")
                copy = previous.copy()
                result = intent_v2(previous)
                self.assertEqual(previous, copy)
                self.assertEqual(result, dict(contract="intent.v2", original_intent=legacy,
                                              intent=expected, target_bps=bps or None, reason="기존 판단"))
                self.assertEqual(intent_v2(dict(previous, contract="intent.v1")), result)
                self.assertEqual(intent_v2(result), result)

    def test_native_actions_preserve_origin(self):
        for name in ("KEEP", "ABSTAIN", "EXIT", "INCREASE_TO", "REDUCE_TO", "REBALANCE_TO"):
            bps = 500 if name.endswith("_TO") else None
            result = intent_v2(dict(intent=name, target_bps=bps, reason="전략 제안"))
            self.assertEqual(result["intent"], name)
            self.assertEqual(result["original_intent"], name)
            self.assertEqual(result["target_bps"], bps)
            self.assertEqual(intent_v2(result), result)

    def test_invalid_target_cannot_imply_an_exit(self):
        for name in ("target", "INCREASE_TO", "REDUCE_TO", "REBALANCE_TO"):
            invalid = [True, False, None, -1, 10_001, 0.0, "0"]
            if name != "target":
                invalid.append(0)
            for value in invalid:
                with self.subTest(name=name, value=value), self.assertRaises(ValueError):
                    intent_v2(dict(intent=name, target_bps=value, reason="유효하지 않은 목표"))
        for action in ("KEEP", "EXIT", "ABSTAIN", "keep", "missing"):
            with self.assertRaises(ValueError):
                intent_v2(dict(intent=action, target_bps=0, reason="유효하지 않은 목표"))

    def test_untrusted_control_fields_version_and_conflicting_origin_are_rejected(self):
        base = dict(intent="REDUCE_TO", target_bps=500, reason="부분 매도")
        for patch in (dict(original_intent="target"), dict(intent="target", contract="intent.v2"),
                      dict(contract="intent.v3"), dict(contract="intent.v1"), dict(allowed=True),
                      dict(side="sell"), dict(risk_cap_bps=1000), dict(qty=100),
                      dict(intent="LIQUIDATE"), dict(reason=" "), dict(reason="ab\ncd")):
            with self.subTest(patch=patch), self.assertRaises(ValueError):
                intent_v2(dict(base, **patch))
