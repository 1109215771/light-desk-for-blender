# SPDX-License-Identifier: GPL-3.0-or-later

LIGHTING_MODES = (
    ('LIGHTS', "灯光", "调整灯光强度、曝光和可见性", 'LIGHT', 0),
    ('CONTRIBUTION', "贡献", "控制光源对各类光线的贡献", 'SHADING_RENDERED', 1),
    ('LIGHT_LINKING', "灯光链接", "指定哪些对象接收光照", 'LINKED', 2),
    ('SHADOW_LINKING', "阴影链接", "指定哪些对象遮挡光照", 'MOD_SHADOW', 3),
)

CONTRIBUTION_CHANNELS = (
    ("漫", "diffuse_factor", "visible_diffuse"),
    ("泽", "specular_factor", "visible_glossy"),
    ("透", "transmission_factor", "visible_transmission"),
    ("体", "volume_factor", "visible_volume_scatter"),
)


def draw_shadow(layout, obj):
    shadow = layout.row(align=True)
    if obj.type == 'LIGHT':
        shadow.enabled = obj.data.is_editable
        shadow.prop(obj.data, "use_shadow", text="影", toggle=True)
    else:
        shadow.prop(obj, "visible_shadow", text="影", toggle=True)


def draw_contribution(layout, obj, engine):
    cycles = engine == 'CYCLES'
    owner = obj if cycles else obj.data
    controls = layout.row(align=True)
    controls.use_property_decorate = False
    if cycles:
        camera = controls.row(align=True)
        camera.enabled = obj.is_editable
        # The RNA property supplies a camera icon even when prop() uses icon='NONE'.
        toggle = camera.operator("wm.context_toggle", text="相", depress=obj.visible_camera)
        toggle.data_path = "ld_target.visible_camera"
    else:
        draw_shadow(controls, obj)
    for label, factor, visibility in CONTRIBUTION_CHANNELS:
        cell = controls.row(align=True)
        cell.enabled = owner.is_editable
        if not cycles:
            cell.active = getattr(obj, visibility)
        cell.prop(owner, visibility if cycles else factor, text=label, toggle=cycles, slider=not cycles)
    if cycles:
        draw_shadow(controls, obj)


def draw_linking(layout, obj, *, shadow):
    prop = "blocker_collection" if shadow else "receiver_collection"
    prefix = "object.light_linking_"
    new = prefix + ("blocker" if shadow else "receiver") + "_collection_new"
    link = prefix + ("blockers_link" if shadow else "receivers_link")
    linking = obj.light_linking
    collection = getattr(linking, prop)

    controls = layout.column(align=True)
    controls.context_pointer_set("object", obj)
    controls.context_pointer_set("active_object", obj)
    selector = controls.row()
    selector.enabled = obj.is_editable
    selector.template_ID(linking, prop, new=new)

    if collection:
        row = controls.row()
        listing = row.column()
        listing.enabled = obj.is_editable and collection.is_editable
        listing.template_light_linking_collection(row, linking, prop)
        remove = row.column()
        remove.enabled = listing.enabled
        remove.operator(prefix + "unlink_from_collection", text="", icon='REMOVE')

    actions = controls.row(align=True)
    actions.enabled = obj.is_editable and (collection is None or collection.is_editable)
    actions.operator(link, text="纳入所选", icon='ADD').link_state = 'INCLUDE'
    actions.operator(link, text="排除所选", icon='REMOVE').link_state = 'EXCLUDE'
