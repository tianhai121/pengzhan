from lxml import etree

from odoo.tests import Form, TransactionCase, tagged, new_test_user


@tagged('post_install', '-at_install')
class TestAngolaAddress(TransactionCase):

    def test_reference_data(self):
        # 校验省、市、区安装数量及上下级归属，避免重复或错列。
        records = self.env['ir.model.data'].search([('module', '=', 'l10n_ao_address')])
        states = records.filtered(lambda row: row.model == 'res.country.state')
        cities = records.filtered(lambda row: row.model == 'res.city')
        self.assertEqual(len(states), 21)
        self.assertEqual(len(cities), 326)
        communes = records.filtered(lambda row: row.model == 'res.city.commune')
        self.assertEqual(len(communes), 378)
        districts = self.env['res.city.commune'].browse(communes.mapped('res_id'))
        self.assertTrue(set(districts.mapped('city_id').ids) <= set(cities.mapped('res_id')))
        self.assertEqual(self.env.ref('l10n_ao_address.commune_ao_cabinda_cacongo_dinge').city_id,
                         self.env.ref('l10n_ao_address.city_ao_cabinda_cacongo'))
        municipalities = self.env['res.city'].browse(cities.mapped('res_id'))
        self.assertEqual(municipalities.mapped('country_id'), self.env.ref('base.ao'))
        self.assertEqual(set(municipalities.mapped('state_id').ids), set(states.mapped('res_id')))
        self.assertEqual(len(municipalities.filtered(
            lambda city: city.state_id == self.env.ref('l10n_ao_address.state_ao_icolo_e_bengo'))), 7)

    def test_defaults_and_legacy_address(self):
        # 默认国家和邮编仅影响新建；显式值、历史地址和原邮编不能被覆盖。
        Partner = self.env['res.partner']
        self.assertEqual(Partner.default_get(['country_id'])['country_id'], self.env.ref('base.ao').id)
        self.assertEqual(Partner.default_get(['zip'])['zip'], '0000')
        self.assertEqual(Partner.with_context(default_country_id=self.env.ref('base.pt').id)
                         .default_get(['country_id'])['country_id'], self.env.ref('base.pt').id)
        partner = Partner.create({'name': 'Address Legacy', 'country_id': self.env.ref('base.pt').id,
                                  'city': 'Lisboa', 'street': 'Rua Original 12', 'street2': 'Andar 2',
                                  'zip': '1000-001'})
        partner.write({'name': 'Address Legacy Updated'})
        self.assertEqual(partner.city, 'Lisboa')
        self.assertEqual(partner.street, 'Rua Original 12')
        self.assertEqual(partner.street2, 'Andar 2')
        self.assertEqual(partner.zip, '1000-001')
        self.assertEqual(partner.country_id, self.env.ref('base.pt'))

    def test_municipality_sync_and_parent_change(self):
        # 市镇选择同步原生地址；换省或国家清除旧市镇但保留详细地址。
        city = self.env.ref('l10n_ao_address.city_ao_luanda_ingombota')
        province = self.env.ref('l10n_ao_address.state_ao_bengo')
        partner = self.env['res.partner'].create({'name': 'Address Selection', 'city_id': city.id,
                                                 'street': 'Rua 1', 'zip': 'legacy'})
        self.assertEqual(partner.city, 'Ingombota')
        self.assertEqual(partner.state_id, city.state_id)
        self.assertIn('Ingombota', partner._display_address())
        partner.write({'state_id': province.id})
        self.assertFalse(partner.city_id)
        self.assertFalse(partner.city)
        self.assertEqual(partner.state_id, province)
        self.assertEqual(partner.street, 'Rua 1')
        partner.write({'city_id': city.id})
        partner.write({'country_id': self.env.ref('base.pt').id, 'state_id': False, 'city': 'Lisboa'})
        self.assertFalse(partner.city_id)
        self.assertEqual(partner.city, 'Lisboa')

    def test_onchange_preserves_selected_province(self):
        # 模拟已有地址切省后的连续 onchange，禁止官方清空城市逻辑连带清空新省。
        city = self.env.ref('l10n_ao_address.city_ao_luanda_ingombota')
        partner = self.env['res.partner'].create({'name': 'Address Onchange', 'city_id': city.id})
        draft = self.env['res.partner'].new(partner.copy_data()[0], origin=partner)
        draft.state_id = self.env.ref('l10n_ao_address.state_ao_bengo')
        draft._onchange_ao_address_parent()
        draft._onchange_city_id()
        self.assertFalse(draft.city_id)
        self.assertEqual(draft.state_id, self.env.ref('l10n_ao_address.state_ao_bengo'))

    def test_view_order_and_domains(self):
        # 验证两种地址表单固定标题、区联动、隐藏补充地址及右侧邮编。
        result = self.env['res.partner'].get_view(self.env.ref('base.view_partner_form').id, 'form')
        arch = etree.fromstring(result['arch'])
        blocks = arch.xpath("//div[@class='o_ao_address_format']")
        self.assertEqual(len(blocks), 2)
        for block in blocks:
            fields = block.xpath('.//group/field')
            names = [node.get('name') for node in fields]
            self.assertEqual(names, ['country_id', 'state_id', 'city_id', 'city', 'commune_id', 'street', 'zip'])
            self.assertTrue(all(node.get('string') for node in fields))
            self.assertEqual(block.xpath(".//field[@name='street2']")[0].get('invisible'), '1')
            city = block.xpath(".//field[@name='city_id']")[0]
            self.assertIn("('state_id', '=', state_id)", city.get('domain'))

    def test_commune_cascade_and_zip(self):
        # 实际表单选择区后同步保存并继承给子联系人；换市清区且不改手工邮编。
        commune = self.env.ref('l10n_ao_address.commune_ao_cabinda_cacongo_dinge')
        Partner = self.env['res.partner']
        with Form(Partner) as form:
            form.name = 'Commune Address'
            self.assertEqual(form.zip, '0000')
            form.state_id = commune.city_id.state_id
            form.city_id = commune.city_id
            form.commune_id = commune
            form.zip = 'custom'
        partner = form.record
        child = Partner.create({'name': 'Commune Child', 'parent_id': partner.id})
        self.assertEqual(child.commune_id, commune)
        self.assertEqual(child.zip, 'custom')
        with Form(partner) as form:
            form.city_id = self.env.ref('l10n_ao_address.city_ao_cabinda_cabinda')
            self.assertFalse(form.commune_id)
            self.assertEqual(form.zip, 'custom')
        self.assertFalse(child.commune_id)
        partner.write({'commune_id': commune.id})
        self.assertEqual(partner.city_id, commune.city_id)
        partner.write({'country_id': self.env.ref('base.pt').id, 'state_id': False, 'city': 'Lisboa'})
        self.assertFalse(partner.city_id)
        self.assertFalse(partner.commune_id)
        self.assertEqual(partner.zip, 'custom')

    def test_commune_access(self):
        # 复用原生联系人权限：内部用户只读区划，联系人管理员可维护。
        reader = new_test_user(self.env, login='ao_address_reader', groups='base.group_user')
        manager = new_test_user(self.env, login='ao_address_manager',
                                groups='base.group_user,base.group_partner_manager')
        Commune = self.env['res.city.commune']
        self.assertTrue(Commune.with_user(reader).search([], limit=1).name)
        for operation in ['create', 'write', 'unlink']:
            self.assertFalse(Commune.with_user(reader).check_access_rights(operation, raise_exception=False))
            self.assertTrue(Commune.with_user(manager).check_access_rights(operation, raise_exception=False))

    def test_form_cascade_and_child_inheritance(self):
        # 使用真实表单 onchange 验证联动，子联系人继续继承父级完整地址。
        Partner = self.env['res.partner']
        city = self.env.ref('l10n_ao_address.city_ao_luanda_ingombota')
        with Form(Partner) as form:
            form.name = 'Address Form'
            self.assertEqual(form.country_id, self.env.ref('base.ao'))
            form.state_id = city.state_id
            form.city_id = city
            form.street = 'Preserved street'
        parent = form.record
        child = Partner.create({'name': 'Address Child', 'parent_id': parent.id})
        self.assertEqual(child.city_id, city)
        self.assertEqual(child.city, 'Ingombota')
        with Form(parent) as form:
            form.state_id = self.env.ref('l10n_ao_address.state_ao_bengo')
            self.assertFalse(form.city_id)
            self.assertEqual(form.state_id, self.env.ref('l10n_ao_address.state_ao_bengo'))
            self.assertEqual(form.street, 'Preserved street')
        with Form(parent) as form:
            form.country_id = self.env.ref('base.pt')
            form.city = 'Lisboa'
        self.assertEqual(child.country_id, self.env.ref('base.pt'))
        self.assertEqual(child.city, 'Lisboa')
