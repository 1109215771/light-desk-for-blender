# SPDX-License-Identifier: GPL-3.0-or-later
"""World controls always edit the real source, even under a temporary mute."""
import bpy
from bpy.props import StringProperty
from . import ACTION_WIDTH, world_source, switches, mix, visibility_states, light_row


def world_inputs(world, engine):
    """Return editable color and strength sockets for a simple world surface."""
    tree = world.node_tree
    if tree is None:
        return None, None
    output = tree.get_output_node('CYCLES' if engine == 'CYCLES' else 'EEVEE')
    if output is None:
        return None, None

    surface = output.inputs['Surface']
    seen = set()
    while surface.is_linked and surface not in seen:
        seen.add(surface)
        link = surface.links[0]
        node = link.from_node
        if not link.is_valid or link.is_muted or node.mute:
            break
        if node.type == 'REROUTE':
            surface = node.inputs[0]
            continue
        if node.type == 'BACKGROUND':
            color = node.inputs['Color']
            strength = node.inputs['Strength']
            return (color if not color.is_linked and not output.inputs['Volume'].is_linked else None,
                    strength if not strength.is_linked else None)
        break
    return None, None


class LD_OT_world(bpy.types.Operator):
    bl_idname = "ld.world"
    bl_label = "新建世界环境"
    bl_options = {'UNDO'}
    action: StringProperty(options={'SKIP_SAVE'})

    def execute(self, context):
        scene, layer = context.scene, context.view_layer
        if self.action != 'NEW' or world_source(scene, layer) or not scene.is_editable:
            return {'CANCELLED'}
        scene.world = bpy.data.worlds.new('World')
        mix(scene, visibility_states(scene, layer), layer)
        return {'FINISHED'}


class LD_OT_world_group(bpy.types.Operator):
    bl_idname = "ld.world_group"
    bl_label = "指定世界环境灯光组"
    bl_options = {'UNDO'}
    group: StringProperty(options={'SKIP_SAVE'})
    create: bpy.props.BoolProperty(options={'SKIP_SAVE'})

    @classmethod
    def description(cls, context, props):
        if props.create:
            return "在当前视图层创建同名灯光组，输出独立的 Cycles 通道"
        return "仅更改世界环境的分组，不重命名其他灯光共用的组"

    def execute(self, context):
        layer = context.view_layer
        world = world_source(context.scene, layer)
        if not world or not world.is_editable:
            return {'CANCELLED'}
        name = world.lightgroup.strip() if self.create else self.group
        if self.create:
            if not name or len(name.encode()) > 63:
                self.report({'WARNING'}, "请输入有效组名，最多 63 字节")
                return {'CANCELLED'}
            if name not in layer.lightgroups:
                name = layer.lightgroups.add(name=name).name
        elif name and name not in layer.lightgroups:
            return {'CANCELLED'}
        world.lightgroup = name
        context.scene.update_tag()
        return {'FINISHED'}


class LD_MT_world_groups(bpy.types.Menu):
    bl_label = "世界环境灯光组"

    def draw(self, context):
        self.layout.operator("ld.world_group",text="未分组",icon='X').group = ""
        for group in context.view_layer.lightgroups:
            self.layout.operator("ld.world_group",text=group.name,translate=False,
                                 icon='FILE_FOLDER').group = group.name


def draw_world(layout, context, world, *, compact, level_split):
    layer = context.view_layer
    row = layout.row()
    row.context_string_set("ld_menu_kind", 'WORLD')
    row.context_pointer_set("ld_target_world", world)
    name, sm, aim, color, strength, exposure = light_row(row, level_split=level_split, compact=compact)
    name.label(text="世界环境 · " + world.name, icon='NONE' if compact else 'WORLD', translate=False)
    switches(sm, [layer], world=True, states=[layer.ld_world])

    color_input, strength_input = world_inputs(world, context.scene.render.engine)
    if not compact:
        aim.label(text="")
    if color_input is not None:
        if compact:
            color = name.row()
            color.ui_units_x = ACTION_WIDTH
        color.enabled = world.is_editable
        color.prop(color_input, 'default_value', text="")
    elif not compact:
        color.label(text="")
    if strength_input is not None:
        strength.enabled = world.is_editable
        strength.prop(strength_input, 'default_value', text="")
    else:
        strength.label(text="")
    exposure.label(text="")
