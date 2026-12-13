# Angola Partner Address

Independent Odoo 17 module. Depends only on the official `base_address_extended` module.

Installation loads 21 provinces (`res.country.state`), 326 municipalities
(`res.city`) and 378 communes (`res.city.commune`) through XML data with
stable external IDs and `noupdate="1"`.
Upgrades preserve user changes to those records. Province codes are internal
name-based identifiers, not ISO subdivision codes.

Partner forms show labelled Country → Province → City (Municipality) →
District (Comuna) → Detailed Address fields, with labelled ZIP on the right.
Municipalities without communes may leave District empty. Internal users may
read communes; the existing Contact Creation group can maintain them.
New contacts default to ZIP `0000`, an editable business placeholder. Existing
postal codes are preserved, including when changing administrative divisions.
Angola is the default for new contacts; users can change the country.
Other countries use the standard free-text City field. Existing city text is
retained until a municipality is selected. Street and postal code remain visible. The complementary address input is
removed from partner forms; existing stored values are preserved. Existing partners are not bulk migrated.

Source: Angola Ministry of Territorial Administration, Lei n.º 14/24,
5 September 2024, annexes I–XXI (municipality and commune columns):
https://mat.gov.ao/media/uploads/Lei_14_24_de_5_de_Setembro_DPA_a22c72891b.pdf

The data uses official Portuguese place names. Interface labels are translated
into Simplified Chinese, Portuguese (Portugal) and Portuguese (Angola).
