"""专题二：词条、二叉树节点、旋转维护与有序容器。"""
import re

from ..parser import canonical, compact, function_name, members, nodes, text, visible_at

LEFT = {"left", "lchild", "leftchild", "lc", "l"}
RIGHT = {"right", "rchild", "rightchild", "rc", "r"}
BALANCE = {"height", "h", "balance", "bf", "balancefactor", "balance_factor", "factor"}
INT_TYPES = {"int", "short", "long", "longlong", "unsigned", "unsignedint", "unsignedlong",
             "signedchar", "int8_t", "int16_t", "int32_t", "int64_t", "uint8_t", "size_t"}


def require_term(root):
    keys = {"word", "key", "term", "keyword", "english"}
    values = {"meaning", "definition", "description", "value", "data", "translation", "explanation", "chinese"}
    for _, fields in members(root):
        strings = {name for name, (typ, decl) in fields.items()
                   if canonical(typ).endswith("string")
                   or (canonical(typ) == "char" and decl.type in {"array_declarator", "pointer_declarator"})}
        if keys & strings and values & strings:
            return 0
    return 1


def _tree_nodes(root):
    for name, fields in members(root):
        own = canonical(name)
        links = {key for key, (typ, decl) in fields.items()
                 if canonical(typ).removeprefix("struct") == own and decl.type == "pointer_declarator"}
        if LEFT & links and RIGHT & links:
            yield fields


def require_bst(root):
    return int(not any(_tree_nodes(root)))


def require_avl(root):
    for fields in _tree_nodes(root):
        if any(canonical(fields[key][0]) in INT_TYPES for key in BALANCE.intersection(fields)):
            return 0
    return 1


def _member(expr):
    if expr is None or expr.type != "field_expression":
        return "", ""
    return compact(expr.child_by_field_name("argument")), canonical(text(expr.child_by_field_name("field")))


def require_maintenance(root):
    functions = nodes(root, "function_definition")
    updaters = set()
    for fn in functions:
        for write in nodes(fn, "assignment_expression"):
            if _member(write.child_by_field_name("left"))[1] in BALANCE:
                updaters.add(canonical(function_name(fn)))
                break
    for fn in functions:
        writes = nodes(fn, "assignment_expression")
        for reverse in writes:
            upper, side = _member(reverse.child_by_field_name("left"))
            lower = compact(reverse.child_by_field_name("right"))
            opposite = LEFT if side in RIGHT else RIGHT if side in LEFT else set()
            if not opposite or not lower.isidentifier() or lower == upper:
                continue
            # 典型旋转：x->right = y->left; y->left = x（也支持先存下中间子树）。
            detached = any(_member(w.child_by_field_name("left"))[0] == lower
                           and _member(w.child_by_field_name("left"))[1] in opposite
                           for w in writes)
            if not detached:
                continue
            updated = {owner for w in writes if w.start_byte > reverse.start_byte
                       for owner, field in [_member(w.child_by_field_name("left"))] if field in BALANCE}
            for call in nodes(fn, "call_expression"):
                if call.start_byte <= reverse.start_byte:
                    continue
                if canonical(compact(call.child_by_field_name("function"))) not in updaters:
                    continue
                args = call.child_by_field_name("arguments")
                if args is not None:
                    updated.update(compact(arg) for arg in args.named_children)
            if {lower, upper} <= updated:
                return 0
    return 1


def no_map_as_core(root):
    directives = nodes(root, "using_declaration", "namespace_alias_definition")
    aliases = nodes(root, "alias_declaration", "type_definition")
    custom_tree = any(_tree_nodes(root))
    count = 0
    for decl in nodes(root, "declaration", "field_declaration"):
        typ = compact(decl.child_by_field_name("type"))
        site = decl
        for alias in reversed(aliases):
            name = alias.child_by_field_name("name") or alias.child_by_field_name("declarator")
            if canonical(typ) == canonical(text(name)) and visible_at(alias, site):
                typ = compact(alias.child_by_field_name("type"))
                site = alias
        imports = {compact(d) for d in directives if visible_at(d, site)}
        for directive in imports:
            match = re.fullmatch(r"namespace(\w+)=std;", directive)
            if match and typ.startswith(match[1] + "::"):
                typ = "std" + typ[len(match[1]):]
        match = re.match(r"^(?:::)?(std::)?(map|set)<", typ)
        if not match or not (match[1] or "usingnamespacestd;" in imports or f"usingstd::{match[2]};" in imports):
            continue
        for var in decl.children_by_field_name("declarator"):
            var = var.child_by_field_name("declarator") if var.type == "init_declarator" else var
            if var is None or var.type not in {"identifier", "field_identifier"}:
                continue
            # 有自己的树时仅报告显式命名为字典/词库的存储，避免将 visited 等辅助集合扣分。
            name = canonical(text(var))
            if name in {"visited", "seen", "cache"}:
                continue
            if not custom_tree or re.search("dict|vocab|entries|wordmap|wordset", name):
                count += 1
    return count
