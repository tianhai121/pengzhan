from odoo.tests import HttpCase, tagged
from odoo.tests.common import new_test_user


@tagged('post_install', '-at_install', '-standard', 'pz_pos_switch')
class TestPosSwitch(HttpCase):

    def setUp(self):
        """在回滚事务内构造切换前的空门店，不加载旧模块或改动现有公司的账套。"""
        super().setUp()
        if 'pos.config' not in self.env or 'ao' not in self.env['account.chart.template']._get_chart_template_mapping():
            self.skipTest('Requires the POS and Angola chart definitions')
        self.company = self.env['res.company'].with_context(default_partner_type='other').create({
            'name': 'POS Chart Test', 'country_id': self.env.ref('base.ao').id,
            'currency_id': self.env.ref('base.AOA').id,
        })
        self.env.flush_all()
        # 正式公司已有报税日记账，保留该项必填约束，只模拟缺失的三项销售点配置。
        self.company.account_tax_periodicity_journal_id = self.env['account.journal'].with_company(self.company).create({
            'name': 'Miscellaneous', 'code': 'MISC', 'type': 'general', 'company_id': self.company.id,
        })
        self.company.chart_template = 'ao'
        self.pos = self.env['pos.config'].with_company(self.company).create({
            'name': 'Chart Test Shop', 'company_id': self.company.id,
            'payment_method_ids': [], 'journal_id': False, 'invoice_journal_id': False,
        })
        self.assertFalse(self.pos.payment_method_ids or self.pos.journal_id or self.pos.invoice_journal_id)

    def test_required_scope(self):
        """原模板保存、撤回切换和跨公司门店均不得跳过原生校验。"""
        settings = self.env['res.config.settings'].with_company(self.company).new({
            'company_id': self.company.id, 'pos_config_id': self.pos.id, 'chart_template': 'ao',
        })
        self.assertTrue(settings.pos_company_has_template)
        self.assertFalse(settings.pz_defer_pos_defaults)
        settings.chart_template = 'cn_large_bis'
        self.assertTrue(settings.pz_defer_pos_defaults)
        settings.chart_template = 'ao'
        self.assertFalse(settings.pz_defer_pos_defaults)
        settings.chart_template = 'cn_large_bis'
        settings.company_id = self.env.company
        self.assertFalse(settings.pz_defer_pos_defaults)

    def test_browser_save(self):
        """从会计设置选择中国大企业并点击保存，检查原生初始化和保存后的必填条件。"""
        groups = 'base.group_system,account.group_account_manager,point_of_sale.group_pos_manager'
        # 安装工资会计时，原生模板会写入薪资结构的日记账。
        if 'hr.payroll.structure' in self.env:
            groups += ',hr_payroll.group_hr_payroll_user'
        user = new_test_user(
            self.env, login='pz_switch_test', company_id=self.company.id, groups=groups,
            context={'default_partner_type': 'other', 'no_reset_password': True},
        )
        action = self.env.ref('account.action_account_config')
        self.browser_js(
            f'/web#action={action.id}',
            """
            const chart = document.querySelector('[name="chart_template"] select');
            if (JSON.parse(chart.value) !== 'ao') throw Error('Unexpected initial chart');
            chart.value = JSON.stringify('cn_large_bis');
            chart.dispatchEvent(new Event('change', {bubbles: true}));
            window.addEventListener('beforeunload', () => console.log('test successful'), {once: true});
            let clicked = false;
            const check = setInterval(() => {
                const problem = document.querySelector('.o_notification_content, .modal-body');
                if (problem) {
                    clearInterval(check);
                    console.error(problem.innerText.slice(0, 220));
                } else if (!clicked && document.querySelector('.o_dirty_warning')) {
                    clicked = true;
                    document.querySelector('.o_form_button_save').click();
                } else if (clicked && document.querySelector('.o_field_invalid')) {
                    clearInterval(check);
                    console.error('Invalid fields: ' + Array.from(document.querySelectorAll('.o_field_invalid'),
                        el => el.getAttribute('name')).join(', '));
                }
            }, 100);
            """,
            ready="""document.querySelector('[name="chart_template"] select') && !!document.querySelector('.o_form_button_save')""",
            login=user.login, timeout=45,
        )
        self.env.invalidate_all()
        self.assertEqual(self.company.chart_template, 'cn_large_bis')
        # 保留模板全部原始编码，另有盘盈和盘亏两项。
        accounts = self.env['account.account'].search([('company_id', '=', self.company.id)])
        source = self.env['account.chart.template']._parse_csv('cn_large_bis', 'account.account', module='l10n_cn')
        self.assertEqual(set(accounts.mapped('code')), {x['code'] for x in source.values()} | {'630101', '671101'})
        self.assertTrue(self.pos.payment_method_ids)
        self.assertEqual(self.pos.journal_id.code, 'POSS')
        self.assertEqual(self.pos.invoice_journal_id.code, 'INV')
        settings = self.env['res.config.settings'].with_company(self.company).new({
            'company_id': self.company.id, 'pos_config_id': self.pos.id, 'chart_template': 'cn_large_bis',
        })
        self.assertTrue(settings.pos_company_has_template)
        self.assertFalse(settings.pz_defer_pos_defaults)
