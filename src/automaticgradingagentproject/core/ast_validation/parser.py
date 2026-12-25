"""Tree-sitter CST 的命名节点视图"""
import re

try:
    from tree_sitter import Language, Parser
    import tree_sitter_c
    import tree_sitter_cpp
    _IMPORT_ERROR = None
except Exception as exc:  # 解析器依赖缺失属于环境问题，交给上层降级而不是让导入失败
    Language = Parser = tree_sitter_c = tree_sitter_cpp = None
    _IMPORT_ERROR = exc

# 扩展名与语言名的对应不依赖语法库是否加载成功，避免解析器故障被误判成源码问题。
SUPPORTED_LANGUAGES = ("c", "cpp")
LANGUAGES = {}
if _IMPORT_ERROR is None:
    try:
        LANGUAGES = {"c": Language(tree_sitter_c.language()), "cpp": Language(tree_sitter_cpp.language())}
    except Exception as exc:
        _IMPORT_ERROR = exc

LOOPS = ("for_statement", "while_statement", "do_statement", "for_range_loop")


class SourceParseError(ValueError):
    """源码无法完整解析，不能据此生成扣分结果。"""


class ParserRuntimeError(RuntimeError):
    """解析器自身不可用或崩溃，与学生源码无关。"""


def walk(node):
    # 缺字段时返回空序列，避免规则在异常语法形状上抛 AttributeError。
    if node is None:
        return
    pending = [node]
    while pending:
        current = pending.pop()
        yield current
        pending.extend(reversed(current.named_children))


def text(node):
    return node.text.decode("utf-8") if node is not None else ""


def nodes(node, *kinds):
    return [item for item in walk(node) if item.type in kinds]


def canonical(name):
    """比较标识符时忽略大小写与空白，避免 Swap / swap 这类写法差异造成漏判。"""
    return re.sub(r"\s+", "", name or "").lower()


def parse(source: str, language="cpp"):
    if _IMPORT_ERROR is not None:
        raise ParserRuntimeError(
            f"parser unavailable: tree-sitter failed to load ({type(_IMPORT_ERROR).__name__})")
    if language not in LANGUAGES:
        raise ValueError(f"unsupported source language: {language}")
    try:
        root = Parser(LANGUAGES[language]).parse(source.encode("utf-8")).root_node
    except Exception as exc:
        raise ParserRuntimeError(
            f"parser crashed while parsing source ({type(exc).__name__})") from exc
    if root.has_error:
        # 缺失的分号等标点是匿名节点，不能只遍历 named_children。
        bad = root
        while not (bad.is_error or bad.is_missing):
            child = next((n for n in bad.children if n.has_error or n.is_missing), None)
            if child is None:
                break
            bad = child
        detail = f'missing "{bad.type}"' if bad.is_missing else "unexpected syntax"
        raise SourceParseError(f"source has syntax error at line {bad.start_point.row + 1}, "
                               f"column {bad.start_point.column + 1}: {detail}")
    return root


def compact(node):
    return re.sub(r"\s+", "", text(node))


def function_name(fn):
    decl = fn.child_by_field_name("declarator")
    while decl is not None and decl.type != "function_declarator":
        decl = decl.child_by_field_name("declarator")
    # 类外定义的 Sorter::quickSort 只保留最后的函数名。
    return compact(decl.child_by_field_name("declarator")).split("::")[-1] if decl else ""


def call_name(callee):
    name = compact(callee)
    if name.startswith("this->"):
        name = name[len("this->"):]
    return name.split("::")[-1]


def calls(node):
    return [call_name(n.child_by_field_name("function")) for n in nodes(node, "call_expression")]


def visible_at(node, site):
    # using / namespace alias 必须在调用之前，且位于其祖先作用域。
    if node.start_byte >= site.start_byte:
        return False
    scope = node.parent
    parent = site
    while parent is not None:
        if parent == scope:
            return True
        parent = parent.parent
    return False


def members(root):
    """逐个读取类或结构体的字段，保留各自的指针和数组修饰。"""
    for record in nodes(root, "class_specifier", "struct_specifier"):
        body = record.child_by_field_name("body")
        if body is None:
            continue
        fields = {}
        for field in body.named_children:
            if field.type != "field_declaration":
                continue
            typ = text(field.child_by_field_name("type"))
            for decl in field.children_by_field_name("declarator"):
                ident = decl
                while ident is not None and ident.type != "field_identifier":
                    if ident.type == "function_declarator":
                        break
                    ident = ident.child_by_field_name("declarator")
                if ident is not None and ident.type == "field_identifier":
                    fields[text(ident).lower()] = (typ, decl)
        yield text(record.child_by_field_name("name")), fields


def _declarator_name(decl):
    ident = decl
    while ident is not None and ident.type not in {"identifier", "field_identifier"}:
        if ident.type == "function_declarator":
            return ""
        ident = ident.child_by_field_name("declarator")
    return text(ident) if ident is not None else ""


def _indirect_param(param):
    """形参是否通过指针、引用或数组间接访问数据。"""
    decl = param.child_by_field_name("declarator")
    return decl is not None and any(
        item.type in {"pointer_declarator", "reference_declarator", "array_declarator"} for item in walk(decl))


def _indirect_write(left):
    """赋值左侧是否经由解引用、下标或成员访问写回数据。"""
    return left is not None and any(
        item.type in {"pointer_expression", "subscript_expression", "field_expression"} for item in walk(left))


def exchangers(root):
    """返回通过两个形参写回数据的函数名集合，不依赖函数名本身。

    学生常用自定义名字的交换函数（Swap、exchange、mySwap…），只按名字匹配会漏判。
    """
    names = set()
    for fn in nodes(root, "function_definition"):
        params = set()
        for param in nodes(fn, "parameter_declaration"):
            if _indirect_param(param):
                name = _declarator_name(param.child_by_field_name("declarator"))
                if name:
                    params.add(name)
        if len(params) < 2:
            continue
        written = set()
        for assign in nodes(fn, "assignment_expression"):
            left = assign.child_by_field_name("left")
            if _indirect_write(left):
                written |= {text(item) for item in nodes(left, "identifier")} & params
        if len(written) >= 2:
            names.add(canonical(function_name(fn)))
    return names
