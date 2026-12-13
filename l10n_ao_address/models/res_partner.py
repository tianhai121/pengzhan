from odoo import api, fields, models


class ResPartner(models.Model):
    _inherit = 'res.partner'

    country_id = fields.Many2one(default=lambda self: self.env.ref('base.ao'))
    zip = fields.Char(default='0000')
    commune_id = fields.Many2one('res.city.commune', string='District',
                                ondelete='restrict', index=True)

    @api.model
    def _address_fields(self):
        # 区随原生地址一起继承及同步给子联系人。
        return super()._address_fields() + ['commune_id']

    @api.onchange('country_id', 'state_id', 'city_id')
    def _onchange_ao_address_parent(self):
        # 上级变化清除不匹配的市镇及区，保留详细地址和未关联市镇的历史文本。
        if self.city_id and (
            self.city_id.country_id != self.country_id
            or self.city_id.state_id != self.state_id
        ):
            self.city_id = False
            self.city = False
        if self.commune_id and self.commune_id.city_id != self.city_id:
            self.commune_id = False

    @api.onchange('commune_id')
    def _onchange_commune_id(self):
        # 选择区时同步所属市、省、国家；邮编默认值与用户手填值不随区划变化覆盖。
        if self.commune_id:
            city = self.commune_id.city_id
            self.city_id = city
            self.state_id = city.state_id
            self.country_id = city.country_id
            self.city = city.name

    @api.onchange('city_id')
    def _onchange_city_id(self):
        # 安哥拉市镇不提供邮编；清空市镇时不能反向清空刚选择的省。
        if (self.country_id.code == 'AO' or self.city_id.country_id.code == 'AO'
                or self._origin.city_id.country_id.code == 'AO'):
            if self.city_id:
                self.country_id = self.city_id.country_id
                self.state_id = self.city_id.state_id
                self.city = self.city_id.name
            elif self._origin.city_id:
                self.city = False
        else:
            return super()._onchange_city_id()

    @api.model
    def _prepare_ao_address_values(self, values):
        # 表单、导入与接口统一从区或市镇解析上级地址，保留显式传入的邮编。
        values = dict(values)
        if values.get('commune_id'):
            values['city_id'] = self.env['res.city.commune'].browse(values['commune_id']).city_id.id
        if values.get('city_id'):
            city = self.env['res.city'].browse(values['city_id'])
            if city.country_id.code == 'AO':
                values.update(country_id=city.country_id.id, state_id=city.state_id.id,
                              city=city.with_context(lang='en_US').name)
        return values

    @api.model_create_multi
    def create(self, vals_list):
        # 批量创建时同步安哥拉市镇名称，不改写未指定市镇的既有地址输入。
        return super().create([self._prepare_ao_address_values(vals) for vals in vals_list])

    def write(self, values):
        # 仅地址修改逐条校正旧市镇与区，普通字段更新保留原生批量写入。
        values = self._prepare_ao_address_values(values)
        if not {'country_id', 'state_id', 'city_id', 'commune_id'} & values.keys():
            return super().write(values)
        for partner in self:
            prepared = dict(values)
            if not prepared.get('city_id') and partner.city_id and (
                prepared.get('country_id', partner.country_id.id) != partner.city_id.country_id.id
                or prepared.get('state_id', partner.state_id.id) != partner.city_id.state_id.id
            ):
                prepared['city_id'] = False
                prepared.setdefault('city', False)
            if not prepared.get('commune_id') and partner.commune_id and (
                prepared.get('city_id', partner.city_id.id) != partner.commune_id.city_id.id
            ):
                prepared['commune_id'] = False
            super(ResPartner, partner).write(prepared)
        return True
