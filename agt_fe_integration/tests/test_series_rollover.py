"""跨年申请的离线回归，禁止调用实际 AGT 服务。"""
from datetime import date, datetime
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock, patch

from odoo.addons.agt_fe_integration.models import series_rollover as ro
from odoo.exceptions import UserError


class RolloverTest(TestCase):
    def test_luanda_day(self):
        """核对本地零点，不依赖服务器日历。"""
        with patch.object(ro.fields.Datetime, "now", return_value=datetime(2026, 12, 31, 23)):
            self.assertEqual(ro.luanda_today(), date(2027, 1, 1))

    def test_window(self):
        """跨年申请在十二月十六日开放，停机次年可补办，关闭开关立即停止。"""
        source = SimpleNamespace(year=2026, rollover_year=2027, next_series_id=False)
        config = SimpleNamespace(active=True, auto_rollover=True, rollover_cooldown=False,
                                 _rollover_sources=lambda: [source])
        source.config_id = config
        eligible = ro.AgtSeries._rollover_eligible
        self.assertFalse(eligible(source, date(2026, 12, 15)))
        self.assertTrue(eligible(source, date(2026, 12, 16)))
        self.assertTrue(eligible(source, date(2027, 1, 2)))
        config.auto_rollover = False
        self.assertFalse(eligible(source, date(2027, 1, 2)))

    def test_target_for_signing(self):
        """申请签名必须来自下一年度，旧系列本身不变。"""
        source = Mock(year=2026, rollover_year=2027, rollover_state="pending", document_type="NC",
                      establishment_number="SEDE", contingency_indicator="N")
        source.new.side_effect = lambda vals: SimpleNamespace(**vals)
        with patch.object(ro, "build_series_request_payload", return_value={"submissionUUID": "test"}) as build:
            self.assertEqual(ro.AgtSeries._rollover_prepare(source), "test")
        request = build.call_args.args[1]
        self.assertEqual((source.year, request.year, request.document_type), (2026, 2027, "NC"))
        self.assertEqual(source.write.call_args.args[0]["rollover_state"], "unknown")

    def test_unknown_never_resubmits(self):
        """空结果或未确认归属时均不允许二次提交。"""
        source = Mock(rollover_state="unknown", rollover_code=False, rollover_uuid="original")
        source.search.return_value.next_series_id.mapped.return_value = []
        source._rollover_list.return_value = {}
        ro.AgtSeries._rollover_reconcile(source)
        source._rollover_wait.assert_called_once()
        source._rollover_list.return_value = {"A": {"submissionUUID": "other"}}
        ro.AgtSeries._rollover_reconcile(source)
        source._rollover_block.assert_called_once()
        source._rollover_accept_item.assert_not_called()
        source._rollover_list.return_value = {"B": {"submissionUUID": "original"}}
        ro.AgtSeries._rollover_reconcile(source)
        source._rollover_accept_item.assert_called_once_with({"submissionUUID": "original"})

    def test_used_series(self):
        """查询得到的在用系列不能从授权首号重新取号。"""
        with self.assertRaises(UserError):
            ro.AgtSeries._rollover_accept_item(Mock(), {"seriesStatus": "U", "lastDocumentCreated": "6"})
