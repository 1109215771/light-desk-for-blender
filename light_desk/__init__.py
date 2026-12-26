# SPDX-License-Identifier: GPL-3.0-or-later
import sys

import bpy
from bpy.app.handlers import persistent
from bpy.props import BoolProperty, StringProperty, PointerProperty, CollectionProperty, EnumProperty, IntProperty
from bpy.types import Operator, PropertyGroup, UIList

from .emission import emissive_objects
from .lighting_modes import LIGHTING_MODES, draw_contribution, draw_linking


class LD_SourceState(PropertyGroup):
    marked: BoolProperty(options=set())
    solo: BoolProperty(options=set())
    mute: BoolProperty(options=set())


class LD_State(PropertyGroup):
    checked: BoolProperty(name="批量勾选", options={'SKIP_SAVE'})
    marked: BoolProperty(options=set())
    emission: BoolProperty(options=set())
    solo: BoolProperty(options=set())
    mute: BoolProperty(options=set())
    suppressed: BoolProperty(options=set())
    viewport: BoolProperty(options=set())
    render: BoolProperty(options=set())


class LD_Fold(PropertyGroup):
    group: StringProperty()


class LD_HiddenObject(PropertyGroup):
    object: PointerProperty(type=bpy.types.Object)


class LD_WorldState(PropertyGroup):
    solo: BoolProperty()
    mute: BoolProperty()
    original: PointerProperty(type=bpy.types.World)
    dark: PointerProperty(type=bpy.types.World)


class LD_OverrideSource(PropertyGroup):
    object: PointerProperty(type=bpy.types.Object)
    collection: PointerProperty(type=bpy.types.Collection)
    solo: BoolProperty()
    mute: BoolProperty()
    emission: BoolProperty()

    @property
    def source(self):
        return self.object or self.collection


def lights(scene):
    return [o for o in scene.objects if o.type == 'LIGHT']


def manual_sources(scene):
    objects = {o for o in scene.objects if o.type != 'LIGHT'}
    collections = set(scene.collection.children_recursive)
    sources = {source: source.ld_state for source in objects | collections if source.ld_state.marked}
    sources.update((entry.source, entry) for entry in scene.ld_override_sources
                   if entry.source in objects or entry.source in collections)
    return dict(sorted(sources.items(), key=lambda pair: pair[0].name.casefold()))


def world_source(scene, layer):
    state = layer.ld_world
    override = layer.world_override
    if state.dark and override == state.dark:
        override = state.original
    return override or scene.world


def visibility_states(scene, layer):
    states = {obj: obj.ld_state for obj in lights(scene) if obj.is_editable}
    states.update((source, state) for source, state in manual_sources(scene).items()
                  if source.is_editable)
    if world_source(scene, layer):
        states[layer] = layer.ld_world
    return states


def add_override_source(scene, source):
    entry = scene.ld_override_sources.add()
    if isinstance(source, bpy.types.Collection):
        entry.collection = source
    else:
        entry.object = source
    return entry


def mark_source(scene, source):
    if source.override_library:
        return add_override_source(scene, source)
    state = source.ld_state
    state.marked = True
    state.solo = state.mute = False
    return state


@persistent
def preserve_override_sources(_):
    # Legacy recovery files may still have the marks on the override itself.
    for scene in bpy.data.scenes:
        for source, state in manual_sources(scene).items():
            if source.override_library and not isinstance(state, LD_OverrideSource):
                entry = add_override_source(scene, source)
                entry.solo, entry.mute = state.solo, state.mute
                if isinstance(source, bpy.types.Object):
                    entry.emission = state.emission


def restore(obj):
    state = obj.ld_state
    if state.suppressed:
        obj.hide_viewport = state.viewport
        obj.hide_render = state.render
        state.suppressed = False


def mix_view_layer(layer, hidden):
    entries = layer.ld_hidden_objects
    for index in reversed(range(len(entries))):
        obj = entries[index].object
        if obj in hidden:
            continue
        if obj and layer.objects.get(obj.name) == obj:
            obj.hide_set(False, view_layer=layer)
        entries.remove(index)

    tracked = {entry.object for entry in entries}
    for obj in hidden:
        if layer.objects.get(obj.name) != obj or obj.hide_get(view_layer=layer):
            continue
        if obj not in tracked:
            entries.add().object = obj
        obj.hide_set(True, view_layer=layer)


def mix_world(layer, hidden):
    state = layer.ld_world
    if not hidden:
        if state.dark and layer.world_override == state.dark:
            layer.world_override = state.original
        if state.dark:
            state.dark = state.original = None
        return
    if state.dark and layer.world_override == state.dark:
        return

    dark = next((world for world in bpy.data.worlds
                 if world.library is None and world.get("light_desk_dark_world")), None)
    if dark is None:
        dark = bpy.data.worlds.new(".Light Desk Dark World")
        dark["light_desk_dark_world"] = True
        dark.color = (0, 0, 0)
        if dark.node_tree is None:
            dark.use_nodes = True
        nodes = dark.node_tree.nodes
        nodes.clear()
        background = nodes.new('ShaderNodeBackground')
        background.inputs['Color'].default_value = (0, 0, 0, 1)
        background.inputs['Strength'].default_value = 0
        output = nodes.new('ShaderNodeOutputWorld')
        dark.node_tree.links.new(background.outputs['Background'], output.inputs['Surface'])
    state.original = layer.world_override
    state.dark = dark
    layer.world_override = dark


def mix(scene, sources, active_layer):
    managed, soloed, muted = set(), set(), set()
    manual = set()
    solo = any(state.solo for state in sources.values())
    for source, state in sources.items():
        if source == active_layer:
            continue
        collection = isinstance(source, bpy.types.Collection)
        members = source.all_objects if collection else (source,)
        managed.update(members)
        if collection or source.type != 'LIGHT':
            manual.update(members)
        if state.solo:
            soloed.update(members)
        if state.mute:
            muted.update(members)

    hidden = muted | (managed - soloed) if solo else muted
    for obj in scene.objects:
        if not obj.is_editable:
            continue
        state = obj.ld_state
        if obj in hidden and obj not in manual:
            if not state.suppressed:
                state.viewport = obj.hide_viewport
                state.render = obj.hide_render
                state.suppressed = True
            obj.hide_viewport = obj.hide_render = True
        else:
            restore(obj)

    # Per-layer hiding leaves source geometry available to collection instances.
    eye_hidden = {obj for obj in hidden & manual if obj.is_editable}
    for layer in scene.view_layers:
        mix_view_layer(layer, eye_hidden)
        world = layer.ld_world
        if layer == active_layer:
            mix_world(layer, layer in sources and (world.mute or (solo and not world.solo)))
        else:
            if world.solo:
                world.solo = False
            if world.dark and not world.mute:
                mix_world(layer, False)


def source_group(source):
    return source.lightgroup if isinstance(source, (bpy.types.Object, bpy.types.World)) else ""


def buckets(context, items):
    groups = {g.name: [] for g in context.view_layer.lightgroups}
    for source in items:
        groups.setdefault(source_group(source), []).append(source)
    groups.setdefault("", [])
    return groups


def visible_groups(context, items):
    wm = context.window_manager
    query = wm.ld_search.strip().casefold()
    folds = {f.group for f in wm.ld_folds}
    for name, members in buckets(context, items).items():
        shown = [source for source in members if query in source.name.casefold()
                 or query in (name or "未分组").casefold()
                 or (isinstance(source, bpy.types.World) and query in "世界环境 world")]
        if not query or shown:
            yield name, members, shown, name in folds and not query


def select_lights(context, items, obj, extend, span):
    wm = context.window_manager
    chosen = {o for o in items if o.ld_state.checked}
    ordered = sorted(lights(context.scene), key=lambda o: o.name.casefold())
    rows = [o for _, _, shown, folded in visible_groups(context, ordered)
            if not folded for o in shown if o.is_editable]
    anchor = next((o for o in rows if str(o.session_uid) == wm.ld_anchor), None)
    if span and anchor and obj in rows:
        first, last = sorted((rows.index(anchor), rows.index(obj)))
        block = set(rows[first:last + 1])
        chosen = chosen | block if extend else block
    else:
        chosen = chosen ^ {obj} if extend and not span else chosen | {obj} if extend else {obj}
        wm.ld_anchor = str(obj.session_uid)
    for o in items:
        o.ld_state.checked = o in chosen

    if context.mode != 'OBJECT':
        return
    layer = context.view_layer
    selectable = {o for o in chosen if o.name in layer.objects and not o.hide_select
                  and o.visible_get(view_layer=layer)}
    for o in list(context.selected_objects):
        if o not in selectable and (o.type == 'LIGHT' or not extend):
            o.select_set(False, view_layer=layer)
    for o in selectable:
        o.select_set(True, view_layer=layer)
    if obj in selectable:
        layer.objects.active = obj
    elif layer.objects.active not in selectable:
        layer.objects.active = next((o for o in reversed(rows) if o in selectable),
                                    next(iter(selectable), None))


def name_button(row, obj, *, show_icon):
    cell = row.row(align=True)
    cell.operator_context = 'INVOKE_DEFAULT'
    button(cell, 'SELECT', f"{obj.name}\n单击选择，Shift 连选，Ctrl 加选或取消，Ctrl + Shift 追加范围",
           target=obj.name, text=obj.name, icon='LIGHT_' + obj.data.type if show_icon else 'NONE',
           on=obj.ld_state.checked)


class LD_OT_group(Operator):
    bl_idname = "ld.group"
    bl_label = "管理灯光组"
    bl_options = {'REGISTER', 'UNDO'}

    action: StringProperty()
    group: StringProperty()
    title: StringProperty(name="组名", maxlen=63)
    assign: BoolProperty(name="移入已勾选的灯光", default=True)

    def invoke(self, context, event):
        self.title = self.group
        return context.window_manager.invoke_props_dialog(self, width=320)

    def draw(self, context):
        if self.action == 'DELETE':
            self.layout.label(text=f"删除灯光组「{self.group}」？", icon='ERROR')
            self.layout.label(text="组内灯光将移至未分组，灯光对象会保留。")
        else:
            self.layout.prop(self, "title")
            if self.action == 'ADD':
                self.layout.prop(self, "assign")

    def execute(self, context):
        groups = context.view_layer.lightgroups
        items = lights(context.scene)
        name = self.title.strip()
        if self.action != 'DELETE':
            if not name or len(name.encode()) > 63 or name in groups or any(
                    o.lightgroup == name and name != self.group for o in items):
                self.report({'WARNING'}, "组名为空、重复或超过 63 字节")
                return {'CANCELLED'}
        if self.action == 'ADD':
            group = groups.add(name=name)
            if self.assign:
                for o in items:
                    if o.ld_state.checked and o.is_editable:
                        o.lightgroup = group.name
                        o.ld_state.checked = False
        elif self.group in groups:
            group = groups[self.group]
            world = world_source(context.scene, context.view_layer)
            owns_world = world and world.is_editable and world.lightgroup == self.group
            if self.action == 'DELETE':
                models = [o for o in manual_sources(context.scene) if isinstance(o, bpy.types.Object)]
                for o in items + models:
                    if o.lightgroup == self.group and o.is_editable:
                        o.lightgroup = ""
                if owns_world:
                    world.lightgroup = ""
                groups.remove(group)
            else:
                group.name = name
                if owns_world and world.lightgroup != group.name:
                    world.lightgroup = group.name
        else:
            return {'CANCELLED'}
        context.scene.update_tag()
        return {'FINISHED'}


class LD_OT_rename_light(Operator):
    bl_idname = "ld.rename_light"
    bl_label = "重命名灯光"
    bl_options = {'UNDO'}

    target: StringProperty(options={'HIDDEN', 'SKIP_SAVE'})
    title: StringProperty(name="灯光名称", options={'SKIP_SAVE'})

    def invoke(self, context, event):
        self.title = self.target
        return context.window_manager.invoke_props_dialog(self, width=320)

    def draw(self, context):
        self.layout.prop(self, "title")

    def execute(self, context):
        obj = context.scene.objects.get(self.target)
        if not obj or obj.type != 'LIGHT' or not obj.is_editable:
            return {'CANCELLED'}
        name = self.title.strip()
        if not name:
            self.report({'WARNING'}, "灯光名称不能为空")
            return {'CANCELLED'}
        obj.name = name
        return {'FINISHED'}


class LD_OT_action(Operator):
    bl_idname = "ld.action"
    bl_label = "灯光管理"
    bl_options = {'UNDO'}

    action: StringProperty()
    target: StringProperty()
    group: StringProperty()
    collection: BoolProperty(options={'HIDDEN', 'SKIP_SAVE'})
    world: BoolProperty(options={'HIDDEN', 'SKIP_SAVE'})
    span: BoolProperty(options={'HIDDEN', 'SKIP_SAVE'})
    additive: BoolProperty(options={'HIDDEN', 'SKIP_SAVE'})
    hint: StringProperty(options={'SKIP_SAVE'})

    @classmethod
    def description(cls, context, properties):
        return properties.hint or cls.bl_label

    def invoke(self, context, event):
        self.additive = self.action in {'SOLO', 'SELECT'} and event.ctrl
        self.span = self.action == 'SELECT' and event.shift
        return self.execute(context)

    def execute(self, context):
        scene = context.scene
        layer = context.view_layer
        action = self.action
        controls_visibility = action in {'SOLO', 'MUTE', 'RESET'}
        items = (visibility_states(scene, layer) if controls_visibility else
                 {o: o.ld_state for o in lights(scene) if o.is_editable})
        if action == 'MOVE' and self.target and not self.collection:
            items.update((source, state) for source, state in manual_sources(scene).items()
                         if isinstance(source, bpy.types.Object) and source.is_editable)
        if action == 'FOLD':
            folds = context.window_manager.ld_folds
            for i, f in enumerate(folds):
                if f.group == self.group:
                    folds.remove(i)
                    break
            else:
                folds.add().group = self.group
            context.area.tag_redraw()
            return {'FINISHED'}
        if action in {'CLEAR', 'RESET'}:
            if action != 'RESET':
                context.window_manager.ld_anchor = ''
            for state in items.values():
                if action == 'RESET':
                    state.solo = state.mute = False
                else:
                    state.checked = False
            if action == 'RESET':
                for view_layer in scene.view_layers:
                    world = view_layer.ld_world
                    if world.solo or world.mute:
                        world.solo = world.mute = False
                mix(scene, items, layer)
            return {'FINISHED'}
        if self.world:
            members = [layer] if controls_visibility and layer in items else []
        elif self.target:
            members = [o for o in items if o != layer and o.name == self.target
                       and isinstance(o, bpy.types.Collection) == self.collection]
        elif action == 'MOVE':
            members = [o for o in items if o.ld_state.checked]
        else:
            members = [source for source in items if source != layer
                       and source_group(source) == self.group]
            if controls_visibility and layer in items:
                if world_source(scene, layer).lightgroup == self.group:
                    members.append(layer)
        if not members:
            return {'CANCELLED'}
        if action == 'CHECK_ONLY_GROUP':
            chosen = set(members)
            context.window_manager.ld_anchor = ''
            for obj, state in items.items():
                state.checked = obj in chosen
        elif action == 'MOVE':
            for o in members:
                o.lightgroup = self.group
                if o.type == 'LIGHT':
                    o.ld_state.checked = False
        elif action == 'SELECT':
            select_lights(context, items, members[0], self.additive, self.span)
        elif controls_visibility:
            key = action.lower()
            if action == 'SOLO' and not self.additive:
                selected = set(members)
                current = {o for o, state in items.items() if state.solo}
                # Repeating the exact solo selection releases it.
                value = current != selected
                for o, state in items.items():
                    state.solo = value and o in selected
            else:
                value = not all(getattr(items[o], key) for o in members)
                for o in members:
                    setattr(items[o], key, value)
            if (action == 'SOLO' and value) or (action == 'MUTE' and not value):
                for o in members:
                    if isinstance(o, bpy.types.Object) and o.type == 'LIGHT' and layer.objects.get(o.name) == o:
                        o.hide_set(False, view_layer=layer)
            mix(scene, items, layer)
        else:
            key = action.lower()
            value = not all(getattr(items[o], key) for o in members)
            for o in members:
                setattr(items[o], key, value)
        return {'FINISHED'}


def button(row, action, hint, group="", target="", text="", icon='NONE', on=False, *,
           collection=False, world=False):
    op = row.operator("ld.action", text=text, icon=icon, depress=on)
    op.action, op.group, op.target, op.hint = action, group, target, hint
    op.collection = collection
    op.world = world


def active_manual_source(context, collection):
    if collection:
        layer_collection = context.view_layer.active_layer_collection
        source = layer_collection.collection if layer_collection else None
        if source == context.scene.collection:
            return None
    else:
        source = context.active_object
        if source and source.type == 'LIGHT':
            return None
    return source if source and source.is_editable else None


def selected_manual_source(context):
    # Selecting a collection in the Outliner can leave the previous object active.
    scene, layer = context.scene, context.view_layer
    obj = context.active_object
    if obj and obj.select_get(view_layer=layer):
        return active_manual_source(context, collection=False)

    windows = [context.window] + [window for window in context.window_manager.windows
                                  if window != context.window]
    for window in windows:
        if not window or window.scene != scene or window.view_layer != layer:
            continue
        for area in window.screen.areas:
            if area.type != 'OUTLINER' or area.spaces.active.display_mode != 'VIEW_LAYER':
                continue
            region = next((region for region in area.regions if region.type == 'WINDOW'), None)
            if region is None:
                continue
            with context.temp_override(window=window, area=area, region=region):
                source = getattr(context, "id", None)
                if (isinstance(source, bpy.types.Collection) and source != scene.collection
                        and source in getattr(context, "selected_ids", ())):
                    return source if source.is_editable else None
    return None


class LD_OT_source(Operator):
    bl_idname = "ld.source"
    bl_label = "设置手动光源"
    bl_options = {'UNDO'}

    collection: BoolProperty(options={'HIDDEN', 'SKIP_SAVE'})
    target: StringProperty(options={'HIDDEN', 'SKIP_SAVE'})
    remove: StringProperty(options={'HIDDEN', 'SKIP_SAVE'})

    @classmethod
    def description(cls, context, properties):
        if properties.remove:
            return "从灯光列表移除此光源"
        if properties.collection:
            return "将大纲视图中的活动集合及其子集合成员纳入 Solo 和静音"
        return "将活动模型纳入 Solo 和静音"

    def execute(self, context):
        scene = context.scene
        sources = manual_sources(scene)
        if self.remove:
            source = next((item for item in sources if item.is_editable and item.name == self.remove
                           and isinstance(item, bpy.types.Collection) == self.collection), None)
        elif self.target:
            if self.collection:
                source = next((c for c in scene.collection.children_recursive
                               if c.is_editable and c.name == self.target), None)
            else:
                source = scene.objects.get(self.target)
                if source and source.type == 'LIGHT':
                    source = None
        else:
            source = active_manual_source(context, self.collection)
        if source is None or not source.is_editable or (source in sources) != bool(self.remove):
            return {'CANCELLED'}
        state = source.ld_state
        if self.remove:
            for index in reversed(range(len(scene.ld_override_sources))):
                if scene.ld_override_sources[index].source == source:
                    scene.ld_override_sources.remove(index)
            if state.marked:
                state.marked = state.solo = state.mute = False
                if not self.collection:
                    state.emission = False
        else:
            mark_source(scene, source)
        layer = context.view_layer
        mix(scene, visibility_states(scene, layer), layer)
        return {'FINISHED'}


class LD_OT_scan_emission(Operator):
    bl_idname = "ld.scan_emission"
    bl_label = "扫描自发光"
    bl_description = "识别自发光模型及集合实例，默认加入 Emission 灯光组"
    bl_options = {'UNDO'}

    def execute(self, context):
        scene, layer = context.scene, context.view_layer
        target = {'CYCLES': 'CYCLES', 'BLENDER_EEVEE': 'EEVEE'}.get(scene.render.engine, 'ALL')
        depsgraph = context.evaluated_depsgraph_get()
        sources = manual_sources(scene)
        candidates = (obj for obj in scene.objects if obj not in sources or not sources[obj].emission)
        added = recognized = skipped = 0
        for obj in emissive_objects(candidates, depsgraph, target):
            state = sources.get(obj)
            if not obj.is_editable:
                skipped += 1
                continue
            if state is None:
                state = mark_source(scene, obj)
                added += 1
            state.emission = True
            if not obj.lightgroup:
                group = layer.lightgroups.get("Emission")
                if group is None:
                    group = layer.lightgroups.add(name="Emission")
                obj.lightgroup = group.name
            recognized += 1
        if recognized:
            mix(scene, visibility_states(scene, layer), layer)
            scene.update_tag()
        message = f"识别 {recognized} 个自发光光源，新增 {added} 个列表条目"
        if skipped:
            message += f"，跳过 {skipped} 个只读对象"
        self.report({'INFO'}, message)
        return {'FINISHED'}


class LD_MT_move(bpy.types.Menu):
    bl_label = "移动到组"
    bl_idname = "LD_MT_move"

    @classmethod
    def poll(cls, context):
        target = getattr(context, "ld_target", None)
        return (getattr(context, "ld_panel_scene", None) is not None
                and getattr(context, "ld_menu_kind", None) in {'LIGHT', 'SOURCE'}
                and target is not None and target.is_editable)

    def draw(self, context):
        target = context.ld_target
        single = "" if target.type == 'LIGHT' and target.ld_state.checked else target.name
        self.layout.operator_context = 'EXEC_DEFAULT'
        for name in [group.name for group in context.view_layer.lightgroups] + [""]:
            button(self.layout, 'MOVE', "更改灯光组", name, single,
                   name or "未分组", 'FILE_FOLDER')


def light_button_context_menu(self, context):
    if getattr(context, "ld_panel_scene", None) is None:
        return
    layout = self.layout
    layout.separator()
    dialogs = layout.column()
    dialogs.operator_context = 'INVOKE_DEFAULT'
    actions = layout.column()
    actions.operator_context = 'EXEC_DEFAULT'
    if LD_MT_move.poll(context):
        target = context.ld_target
        is_light = target.type == 'LIGHT'
        if is_light:
            dialogs.operator("ld.rename_light", icon='GREASEPENCIL').target = target.name
            dialogs.operator("ld.aim", icon='VIEW_CAMERA').target = target.name
            color = layout.row()
            color.enabled = target.data.is_editable
            color.prop(target.data, "color", text="颜色")
        actions.menu("LD_MT_move", icon='FILE_FOLDER')
        if target.lightgroup:
            button(actions, 'MOVE', "移到未分组",
                   target="" if is_light and target.ld_state.checked else target.name,
                   text="移出灯光组", icon='REMOVE')
    elif getattr(context, "ld_menu_kind", None) == 'GROUP':
        group = context.ld_group_name
        if group in context.view_layer.lightgroups:
            rename = dialogs.operator("ld.group", text="重命名灯光组", icon='GREASEPENCIL')
            rename.action, rename.group = 'RENAME', group
            delete = dialogs.operator("ld.group", text="删除灯光组", icon='X')
            delete.action, delete.group = 'DELETE', group
        if any(obj.is_editable and obj.lightgroup == group for obj in lights(context.scene)):
            button(actions, 'CHECK_ONLY_GROUP', "仅勾选此组的灯光，包括搜索隐藏项", group,
                   text="仅勾选此组", icon='CHECKBOX_HLT')
    elif getattr(context, "ld_menu_kind", None) == 'WORLD':
        world = getattr(context, "ld_target_world", None)
        if world and world.is_editable:
            actions.menu("LD_MT_world_groups", text="移动到组", icon='FILE_FOLDER')
            if world.lightgroup and world.lightgroup not in context.view_layer.lightgroups:
                actions.operator("ld.world_group", text="创建同名组", icon='ADD').create = True
    general = layout.column()
    general.operator_context = 'INVOKE_DEFAULT'
    general.operator("ld.group", text="新建组", icon='NEWFOLDER').action = 'ADD'
    reset = layout.column()
    reset.operator_context = 'EXEC_DEFAULT'
    button(reset, 'RESET', "清除全部 Solo 和 Mute，恢复可见性", text="重置 S/M", icon='LOOP_BACK')


def draw_search(row, wm):
    row.alignment = 'LEFT'
    search = row.row()
    search.ui_units_x = 8
    search.prop(wm, "ld_search", text="", icon='VIEWZOOM')


def set_group_menu(layout, name):
    layout.context_string_set("ld_menu_kind", 'GROUP')
    layout.context_string_set("ld_group_name", name)


def checkbox_cell(layout):
    cell = layout.row()
    cell.ui_units_x = 1
    return cell


def draw_checkbox(layout, checked, hint, *, group="", target=""):
    button(layout, 'CHECKED', hint, group, target,
           icon='CHECKBOX_HLT' if checked else 'CHECKBOX_DEHLT', on=checked)


def draw_group_name(row, name, members, editable, folded):
    set_group_menu(row, name)
    checked = checkbox_cell(row)
    if editable:
        draw_checkbox(checked, all(o.ld_state.checked for o in editable),
                      "勾选或取消整组，包括搜索隐藏项", group=name)
    else:
        checked.label(text="")
    button(row, 'FOLD', "展开或折叠灯光组", name,
           text=f"{name or '未分组'}  ({len(members)})",
           icon='TRIA_RIGHT' if folded else 'TRIA_DOWN')


# Keep the duplicate window small on Windows without touching other Blender instances.
def window_handles():
    if sys.platform != 'win32':
        return set()
    import ctypes
    import os
    from ctypes import wintypes as w
    user = ctypes.windll.user32
    handles = set()

    @ctypes.WINFUNCTYPE(w.BOOL, w.HWND, w.LPARAM)
    def collect(hwnd, param):
        pid = w.DWORD()
        user.GetWindowThreadProcessId(w.HWND(hwnd), ctypes.byref(pid))
        if pid.value == os.getpid() and user.IsWindowVisible(w.HWND(hwnd)):
            handles.add(hwnd)
        return True

    user.EnumWindows(collect, 0)
    return handles


def compact_window(before):
    import ctypes
    from ctypes import wintypes as w
    added = window_handles() - before
    if len(added) == 1:
        hwnd = w.HWND(added.pop())
        user = ctypes.windll.user32
        if not user.IsZoomed(hwnd):
            scale = bpy.context.preferences.system.ui_scale
            user.SetWindowPos(hwnd, None, 0, 0, int(540 * scale), int(400 * scale), 0x16)


class LD_OT_aim(Operator):
    bl_idname = "ld.aim"
    bl_label = "从灯光观察"
    bl_description = "新开独立视口并锁定局部相机，导航时移动灯光"
    target: StringProperty()

    def execute(self, context):
        obj = context.scene.objects.get(self.target)
        if not obj or obj.type != 'LIGHT' or obj.name not in context.view_layer.objects or not obj.visible_get():
            self.report({'WARNING'}, "请先让灯光在当前视图层可见")
            return {'CANCELLED'}
        wm = context.window_manager
        previous = {w.as_pointer() for w in wm.windows}
        handles = window_handles()
        if not bpy.ops.screen.area_dupli.poll():
            return {'CANCELLED'}
        bpy.ops.screen.area_dupli('INVOKE_DEFAULT')
        window = next((w for w in wm.windows if w.as_pointer() not in previous), None)
        if not window:
            self.report({'ERROR'}, "无法复制 3D 视口")
            return {'CANCELLED'}
        area = window.screen.areas[0]
        area.type = 'VIEW_3D'
        space = area.spaces.active
        space.use_local_camera = True
        space.camera = obj
        space.show_region_ui = space.show_region_toolbar = False
        space.overlay.show_overlays = False
        space.region_3d.view_perspective = 'CAMERA'
        space.region_3d.view_camera_zoom = 0
        space.region_3d.view_camera_offset = (0, 0)
        space.lock_camera = True
        area.tag_redraw()
        if sys.platform == 'win32':
            compact_window(handles)
        return {'FINISHED'}


ACTION_WIDTH = 1.15


def switches(row, members, group="", target="", *, collection=False, world=False, states=None):
    if states is None:
        states = [o.ld_state for o in members]
    row = row.row(align=True)
    row.alignment = 'LEFT'
    for key, label, hint in [('solo', 'S', "Solo · 单击独奏，再次单击取消。Ctrl + 单击加入或移出独奏"),
                             ('mute', 'M', "Mute · 静音，优先于独奏")]:
        count = sum(getattr(state, key) for state in states)
        cell = row.row()
        cell.ui_units_x = ACTION_WIDTH
        cell.enabled = bool(members)
        if key == 'solo':
            cell.operator_context = 'INVOKE_DEFAULT'
        button(cell, key.upper(), hint, group, target,
               label + ("·" if 0 < count < len(members) else ""),
               on=bool(count) and count == len(members), collection=collection, world=world)


class LD_MT_sources(bpy.types.Menu):
    bl_idname = "LD_MT_sources"
    bl_label = "添加手动光源"

    def draw(self, context):
        source = selected_manual_source(context)
        if source is None:
            self.layout.label(text="请先选中模型或集合", icon='INFO')
            return
        collection = isinstance(source, bpy.types.Collection)
        row = self.layout.row()
        row.enabled = source not in manual_sources(context.scene)
        icon = 'OUTLINER_COLLECTION' if collection else 'OBJECT_DATA'
        op = row.operator("ld.source", text=source.name, icon=icon)
        op.collection, op.target = collection, source.name


def light_row(layout, *, level_split=None, compact=False):
    sections = layout.split(factor=level_split, align=True) if level_split is not None else layout
    row = sections.row(align=True)
    name = row.row(align=True)
    row.separator(factor=0.25)
    visibility = row.row(align=True)
    visibility.ui_units_x = 2 * ACTION_WIDTH + 0.2
    aim = color = None
    if not compact:
        row.separator(factor=0.25)
        aim = row.row()
        aim.ui_units_x = ACTION_WIDTH
        row.separator(factor=0.25)
        color = row.row()
        color.ui_units_x = ACTION_WIDTH
    if level_split is not None:
        levels = sections.split(factor=0.55, align=True)
        strength = levels.row()
        exposure = levels.row()
        return name, visibility, aim, color, strength, exposure
    return name, visibility, aim, color


def draw_source(layout, source, state, *, compact, level_split):
    collection = isinstance(source, bpy.types.Collection)
    row = layout.row()
    row.context_string_set("ld_menu_kind", 'PANEL' if collection else 'SOURCE')
    if not collection:
        row.context_pointer_set("ld_target", source)
    row.enabled = source.is_editable
    name, visibility, aim, color, strength, exposure = light_row(row, level_split=level_split, compact=compact)
    op = checkbox_cell(name).operator("ld.source", text="", icon='X')
    op.collection, op.remove = collection, source.name
    name.separator(factor=0.25)
    icon = 'OUTLINER_COLLECTION' if collection else 'MATERIAL' if state.emission else 'OBJECT_DATA'
    name.label(text=source.name, icon='NONE' if compact else icon)
    switches(visibility, [source], target=source.name, collection=collection, states=[state])
    if not compact:
        aim.label(text="")
        color.label(text="")
    strength.label(text="")
    exposure.label(text="")


from .world import draw_world, LD_OT_world, LD_OT_world_group, LD_MT_world_groups


def draw_light(layout, obj, *, compact, level_split):
    data = obj.data
    layout.context_string_set("ld_menu_kind", 'LIGHT')
    layout.context_pointer_set("ld_target", obj)
    row = layout.row()
    row.enabled = obj.is_editable
    name, visibility, aim, color, strength, exposure = light_row(row, level_split=level_split, compact=compact)
    draw_checkbox(checkbox_cell(name), obj.ld_state.checked, "勾选或取消这盏灯", target=obj.name)
    name.separator(factor=0.25)
    name_button(name, obj, show_icon=not compact)
    switches(visibility, [obj], target=obj.name)
    if not compact:
        aim.operator("ld.aim", text="", icon='VIEW_CAMERA').target = obj.name
        color.enabled = data.is_editable
        color.prop(data, "color", text="")
    strength.enabled = exposure.enabled = data.is_editable
    strength.prop(data, "energy", text="")
    exposure.prop(data, "exposure", text="")


def lighting_mode_rows(context, items, sources):
    engine = context.scene.render.engine
    if engine not in {'CYCLES', 'BLENDER_EEVEE'}:
        yield "INFO", "请使用 Cycles 或 EEVEE"
        return
    emitters = list(items)
    if engine == 'CYCLES':
        emitters.extend(source for source in sources
                        if isinstance(source, bpy.types.Object) and source.type == 'MESH')
        emitters.sort(key=lambda source: source.name.casefold())
    if not emitters:
        yield "INFO", "场景中还没有可用的光源"
        return
    for name, members, shown, folded in visible_groups(context, emitters):
        if not shown:
            continue
        yield "GROUP", (name, members, folded)
        if not folded:
            for obj in shown:
                yield "EMITTER", obj


def light_rows(context, items, sources, world):
    ordered = [*items, *sources]
    if world:
        ordered.append(world)
    if not ordered:
        yield "INFO", "场景中还没有灯光"
    ordered.sort(key=lambda source: source.name.casefold())
    for name, members, shown, folded in visible_groups(context, ordered):
        yield "GROUP", (name, members, folded)
        if not folded:
            for source in shown:
                yield "SOURCE", source
    if not world and not context.window_manager.ld_search.strip() and context.scene.is_editable:
        yield "NEW_WORLD", None


def draw_group_row(layout, context, name, members, folded, *, sources, world, compact):
    editable = [source for source in members if source != world and source.is_editable]
    checkable = [source for source in editable if source not in sources]
    states = [sources.get(source, source.ld_state) for source in editable]
    if world in members:
        editable.append(context.view_layer)
        states.append(context.view_layer.ld_world)
    title, visibility, aim, color = light_row(layout, compact=compact)
    draw_group_name(title, name, members, checkable, folded)
    if editable:
        set_group_menu(visibility, name)
        switches(visibility, editable, name, states=states)
    else:
        visibility.label(text="")
    if not compact:
        aim.label(text="")
        color.label(text="")


def draw_emitter(layout, context, obj, mode, compact):
    row = layout.split(factor=0.28 if mode == 'CONTRIBUTION' else 0.57, align=True)
    row.context_string_set("ld_menu_kind", 'LIGHT' if obj.type == 'LIGHT' else 'SOURCE')
    row.context_pointer_set("ld_target", obj)
    title = row.row()
    title.enabled = obj.is_editable
    if obj.type == 'LIGHT':
        name_button(title, obj, show_icon=not compact)
    else:
        title.label(text=obj.name, icon='MESH_DATA')
    if mode == 'CONTRIBUTION':
        draw_contribution(row, obj, context.scene.render.engine)
    else:
        shadow = mode == 'SHADOW_LINKING'
        collection = obj.light_linking.blocker_collection if shadow else obj.light_linking.receiver_collection
        row.context_string_set("ld_link_mode", mode)
        icon = 'OUTLINER_COLLECTION' if collection else 'LINKED'
        row.popover(panel="LD_PT_link_settings", text=collection.name if collection else "链接设置",
                    icon='NONE' if compact else icon, translate=collection is None)


class LD_PT_link_settings(bpy.types.Panel):
    bl_label = "链接设置"
    bl_space_type = 'VIEW_3D'
    bl_region_type = 'HEADER'
    bl_ui_units_x = 16

    @classmethod
    def poll(cls, context):
        return getattr(context, "ld_link_mode", None) is not None and getattr(context, "ld_target", None) is not None

    def draw(self, context):
        obj = context.ld_target
        self.layout.label(text=obj.name, translate=False)
        draw_linking(self.layout, obj, shadow=context.ld_link_mode == 'SHADOW_LINKING')


class LD_ListSlot(PropertyGroup):
    pass


class LD_UL_rows(UIList):
    draw_row = None

    def draw_item(self, context, layout, data, item, icon, active_data, active_propname, index):
        layout.context_pointer_set("ld_panel_scene", context.scene)
        type(self).draw_row(layout, index)

    def draw_filter(self, context, layout):
        # The panel's search already filters both group and light names.
        pass


def draw_scroll_list(layout, context, mode, rows, draw_row):
    wm = context.window_manager
    slots = wm.ld_list_slots
    # UIList needs an RNA collection. Keep only empty slots in the window manager;
    # the group and light data belong to this panel draw and can differ by window.
    while len(slots) < len(rows):
        slots.add()
    while len(slots) > len(rows):
        slots.remove(len(slots) - 1)
    height = context.region.height / context.preferences.system.ui_scale
    # Reserve space for the panel header, toolbar, and the list's bottom edge.
    capacity = max(1, int((height - 160) / 21))
    visible = max(1, min(len(rows), capacity))
    LD_UL_rows.draw_row = lambda row, index: draw_row(row, *rows[index])
    try:
        layout.template_list("LD_UL_rows", mode, wm, "ld_list_slots", wm, "ld_list_active",
                             rows=visible, maxrows=visible, sort_lock=True)
    finally:
        LD_UL_rows.draw_row = None


class LD_PT_lights(bpy.types.Panel):
    bl_label = "灯光管理器"
    bl_space_type = 'VIEW_3D'
    bl_region_type = 'UI'
    bl_category = "灯光"
    bl_order = 0

    def draw(self, context):
        layout = self.layout
        layout.context_pointer_set("ld_panel_scene", context.scene)
        wm = context.window_manager
        items = sorted(lights(context.scene), key=lambda o: o.name.casefold())
        mode = wm.ld_lighting_mode
        selector = layout.row()
        selector.alignment = 'LEFT'
        selector.prop(wm, "ld_lighting_mode", text="")
        draw_search(layout.row(), wm)
        width = max(1, context.region.width / context.preferences.system.ui_scale - 45)
        compact = width < 290
        sources = manual_sources(context.scene)
        world = None
        if mode == 'LIGHTS':
            tools = layout.row(align=True)
            tools.alignment = 'LEFT'
            scan = tools.row(align=True)
            scan.ui_units_x = 5.75
            scan.operator("ld.scan_emission", icon='VIEWZOOM')
            add = tools.row(align=True)
            add.ui_units_x = 1
            add.menu("LD_MT_sources", text="", icon='ADD')
            world = world_source(context.scene, context.view_layer)
            rows = list(light_rows(context, items, sources, world))
        else:
            rows = list(lighting_mode_rows(context, items, sources))
        if not rows:
            rows.append(("INFO", "没有符合条件的光源"))
        level_split = max(0.40, 1 - 122 / width)

        def draw_row(row, kind, item):
            if kind == "GROUP":
                if mode == 'LIGHTS':
                    draw_group_row(row, context, *item, sources=sources, world=world, compact=compact)
                else:
                    draw_group_name(row, item[0], item[1], [], item[2])
            elif kind == "EMITTER":
                draw_emitter(row, context, item, mode, compact)
            elif kind == "SOURCE":
                if item == world:
                    draw_world(row, context, world, compact=compact, level_split=level_split)
                elif item in sources:
                    draw_source(row, item, sources[item], compact=compact, level_split=level_split)
                else:
                    draw_light(row, item, compact=compact, level_split=level_split)
            elif kind == "NEW_WORLD":
                row.operator("ld.world", text="新建世界环境", icon='WORLD').action = 'NEW'
            else:
                row.label(text=item, icon='INFO')

        draw_scroll_list(layout, context, mode, rows, draw_row)


classes = (LD_SourceState, LD_State, LD_Fold, LD_HiddenObject, LD_WorldState, LD_OverrideSource,
           LD_OT_group, LD_OT_rename_light, LD_OT_action, LD_OT_source, LD_OT_scan_emission,
           LD_OT_world, LD_OT_world_group, LD_MT_world_groups,
           LD_MT_sources, LD_MT_move, LD_OT_aim, LD_ListSlot, LD_UL_rows, LD_PT_link_settings,
           LD_PT_lights)


def register():
    for cls in classes:
        bpy.utils.register_class(cls)
    bpy.types.Object.ld_state = PointerProperty(type=LD_State)
    bpy.types.Collection.ld_state = PointerProperty(type=LD_SourceState)
    bpy.types.Scene.ld_override_sources = CollectionProperty(type=LD_OverrideSource)
    bpy.types.ViewLayer.ld_hidden_objects = CollectionProperty(type=LD_HiddenObject)
    bpy.types.ViewLayer.ld_world = PointerProperty(type=LD_WorldState)
    bpy.types.WindowManager.ld_anchor = StringProperty(options={'SKIP_SAVE'})
    bpy.types.WindowManager.ld_search = StringProperty(name="查找灯光或组", options={'SKIP_SAVE'})
    bpy.types.WindowManager.ld_lighting_mode = EnumProperty(
        name="功能区", items=LIGHTING_MODES, default='LIGHTS', options={'SKIP_SAVE'})
    bpy.types.WindowManager.ld_folds = CollectionProperty(type=LD_Fold, options={'SKIP_SAVE'})
    bpy.types.WindowManager.ld_list_slots = CollectionProperty(type=LD_ListSlot, options={'SKIP_SAVE'})
    # The existing light buttons handle selection, including Shift and Ctrl.
    bpy.types.WindowManager.ld_list_active = IntProperty(get=lambda _: -1, set=lambda _wm, _index: None,
                                                        options={'SKIP_SAVE'})


    bpy.app.handlers.save_pre.append(preserve_override_sources)
    bpy.types.UI_MT_button_context_menu.append(light_button_context_menu)


def unregister():
    bpy.types.UI_MT_button_context_menu.remove(light_button_context_menu)
    bpy.app.handlers.save_pre.remove(preserve_override_sources)
    for scene in bpy.data.scenes:
        for entry in scene.ld_override_sources:
            entry.solo = entry.mute = False
        for layer in scene.view_layers:
            mix_view_layer(layer, set())
            if layer.ld_world.solo or layer.ld_world.mute:
                layer.ld_world.solo = layer.ld_world.mute = False
            mix_world(layer, False)
    for obj in bpy.data.objects:
        if obj.is_editable:
            restore(obj)
            if obj.ld_state.solo or obj.ld_state.mute:
                obj.ld_state.solo = obj.ld_state.mute = False
    for collection in bpy.data.collections:
        if collection.is_editable and (collection.ld_state.solo or collection.ld_state.mute):
            collection.ld_state.solo = collection.ld_state.mute = False
    del bpy.types.WindowManager.ld_list_active
    del bpy.types.WindowManager.ld_list_slots
    del bpy.types.WindowManager.ld_folds
    del bpy.types.WindowManager.ld_anchor
    del bpy.types.WindowManager.ld_search
    del bpy.types.WindowManager.ld_lighting_mode
    del bpy.types.ViewLayer.ld_hidden_objects
    del bpy.types.ViewLayer.ld_world
    del bpy.types.Scene.ld_override_sources
    del bpy.types.Collection.ld_state
    del bpy.types.Object.ld_state
    for cls in reversed(classes):
        bpy.utils.unregister_class(cls)
