# SPDX-License-Identifier: GPL-3.0-or-later


def input_source(socket, groups):
    """Follow shader links through reroutes, muted nodes and group boundaries."""
    while socket is not None:
        node = socket.node
        if not socket.is_output:
            link = next((link for link in socket.links if link.is_valid and not link.is_muted), None)
            if link is None:
                break
            socket = link.from_socket
        elif node.mute:
            socket = next((link.from_socket for link in node.internal_links if link.to_socket == socket), None)
        elif node.type == 'REROUTE':
            socket = node.inputs[0]
        elif node.type == 'GROUP' and node.node_tree:
            output = next((n for n in node.node_tree.nodes if n.type == 'GROUP_OUTPUT' and n.is_active_output), None)
            socket = next((s for s in output.inputs if s.identifier == socket.identifier), None) if output else None
            groups = (*groups, node)
        elif node.type == 'GROUP_INPUT' and groups:
            socket = next((s for s in groups[-1].inputs if s.identifier == socket.identifier), None)
            groups = groups[:-1]
        else:
            break
    return socket, groups


def constant_value(socket, groups):
    socket, _ = input_source(socket, groups)
    if socket is not None and (not socket.is_output or socket.node.type in {'VALUE', 'RGB'}):
        return getattr(socket, "default_value", None)
    return None


def can_emit(color, strength, groups):
    for socket in (color, strength):
        value = constant_value(socket, groups)
        if value is None:
            continue
        if isinstance(value, (float, int)):
            if value <= 0:
                return False
        elif max(value[:3]) <= 0:
            return False
    return True


def emissive_material(material, target):
    tree = material.node_tree
    output = tree.get_output_node(target) if tree else None
    if output is None:
        return False
    pending = [(output.inputs['Surface'], ())]
    seen = set()
    while pending:
        socket, groups = input_source(*pending.pop())
        if socket is None or not socket.is_output or (socket, groups) in seen:
            continue
        seen.add((socket, groups))
        node = socket.node
        if node.type == 'EMISSION':
            if can_emit(node.inputs['Color'], node.inputs['Strength'], groups):
                return True
        elif node.type == 'BSDF_PRINCIPLED':
            if can_emit(node.inputs['Emission Color'], node.inputs['Emission Strength'], groups):
                return True
        elif node.type == 'ADD_SHADER':
            pending.extend((shader, groups) for shader in node.inputs)
        elif node.type == 'MIX_SHADER':
            factor = constant_value(node.inputs[0], groups)
            if not isinstance(factor, (float, int)) or factor < 1:
                pending.append((node.inputs[1], groups))
            if not isinstance(factor, (float, int)) or factor > 0:
                pending.append((node.inputs[2], groups))
    return False


def emissive_objects(objects, depsgraph, target):
    materials = {}
    collections = {}

    def emits(obj):
        collection = obj.instance_collection if obj.instance_type == 'COLLECTION' else None
        if collection:
            if collection not in collections:
                # Mark this collection before descending into nested instances.
                collections[collection] = False
                collections[collection] = any(emits(member) for member in collection.all_objects)
            return collections[collection]
        if obj.type in {'LIGHT', 'CAMERA', 'EMPTY'}:
            return False
        for slot in obj.evaluated_get(depsgraph).material_slots:
            material = slot.material
            if material is None:
                continue
            if material not in materials:
                materials[material] = emissive_material(material, target)
            if materials[material]:
                return True
        return False

    return filter(emits, objects)
