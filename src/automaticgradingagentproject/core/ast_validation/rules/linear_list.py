"""专题一的语法结构启发式规则；识别边界见 README。"""
import re

from ..parser import (LOOPS, call_name, calls, canonical, compact, exchangers,
                      function_name, nodes, text, visible_at)

SORTS = {"sort", "stable_sort", "partial_sort", "partial_sort_copy", "nth_element",
         "qsort", "make_heap", "sort_heap", "push_heap", "pop_heap"}

# 标准交换写法；学生自定义的交换函数由 parser.exchangers() 按结构识别，不靠名字。
SWAPS = {"swap", "iter_swap", "swap_ranges", "exchange"}

# 顺序表里用来表示长度或容量的整型字段。
LENGTH_TYPES = {"int", "unsigned", "unsignedint", "long", "longlong", "unsignedlong",
                "unsignedlonglong", "short", "size_t", "std::size_t",
                "int32_t", "int64_t", "uint32_t", "uint64_t"}


def no_std_sort(root):
    count = 0
    directives = nodes(root, "using_declaration", "namespace_alias_definition")
    definitions = {function_name(n) for n in nodes(root, "function_definition")}
    for call in nodes(root, "call_expression"):
        callee = compact(call.child_by_field_name("function")).lstrip(":")
        callee = re.sub(r"<.*>$", "", callee)
        using = [compact(n) for n in directives if visible_at(n, call)]
        for directive in using:
            match = re.fullmatch(r"namespace(\w+)=(std(?:::\w+)*);", directive)
            if match and callee.startswith(match[1] + "::"):
                callee = match[2] + callee[len(match[1]):]
        name = callee.split("::")[-1]
        if name not in SORTS:
            continue
        standard = callee.startswith("std::")
        if "::" not in callee and callee not in definitions:
            standard |= name == "qsort" or "usingnamespacestd;" in using or f"usingstd::{name};" in using
        count += int(standard)
    return count


def require_linear_list(root):
    for record in nodes(root, "struct_specifier", "class_specifier"):
        body = record.child_by_field_name("body")
        if body is None:
            continue
        fields = [n for n in body.named_children if n.type == "field_declaration"]
        name = canonical(text(record.child_by_field_name("name")))
        self_types = {name, "struct" + name}
        arrays = [f for f in fields if nodes(f, "array_declarator")]
        pointers = [f for f in fields if nodes(f, "pointer_declarator")]
        scalar = [f for f in fields if not nodes(f, "array_declarator", "pointer_declarator", "function_declarator")]
        # 顺序表：内置数组/非自指针存储 + 整型长度/容量字段。
        lengths = [f for f in scalar if canonical(text(f.child_by_field_name("type"))) in LENGTH_TYPES]
        buffers = arrays + [f for f in pointers
                            if canonical(text(f.child_by_field_name("type"))) not in self_types]
        if buffers and lengths:
            return 0
        # 链表：自类型指针 + 至少一个数据字段；拒绝常见的双孩子树节点。
        links = [f for f in pointers if canonical(text(f.child_by_field_name("type"))) in self_types]
        link_names = {canonical(text(n)) for f in links for n in nodes(f, "field_identifier")}
        if links and len(links) <= 2 and any(f not in links for f in fields):
            if not ({"left", "right"} <= link_names or {"lchild", "rchild"} <= link_names):
                return 0
    return 1


def _comparison(node):
    return any(text(n.child_by_field_name("operator")) in {"<", ">", "<=", ">="}
               for n in nodes(node, "binary_expression"))


def _swap_call(call, helpers):
    """这次调用是否交换了两个元素：标准交换、按结构识别出的交换函数，或名字含 swap/exchange。"""
    args = call.child_by_field_name("arguments")
    if args is None or len(args.named_children) < 2:
        return False
    tail = canonical(call_name(call.child_by_field_name("function"))).split("::")[-1]
    return tail in SWAPS or tail in helpers or "swap" in tail or "exchange" in tail


def _writes_elements(node, helpers=frozenset()):
    """是否真的改写了序列元素：直接对下标赋值，或调用交换函数。"""
    if any(nodes(assign.child_by_field_name("left"), "subscript_expression")
           for assign in nodes(node, "assignment_expression")):
        return True
    return any(_swap_call(call, helpers) for call in nodes(node, "call_expression"))


def _partition(node, helpers=frozenset()):
    return bool(nodes(node, *LOOPS) and nodes(node, "subscript_expression")
                and _comparison(node) and _writes_elements(node, helpers))


def require_quick_sort(root):
    helpers = exchangers(root)
    functions = nodes(root, "function_definition")
    partitions = {canonical(function_name(f)) for f in functions if _partition(f, helpers)}
    for fn in functions:
        name = canonical(function_name(fn))
        invoked = [canonical(item) for item in calls(fn)]
        # 常见递归快排：分区结构（内联或辅助函数）+ 两个子区间递归调用。
        if name and invoked.count(name) >= 2 and nodes(fn, "if_statement"):
            # 快排先分区再递归；归并排序先递归再合并，不能复用同一证据。
            sites = nodes(fn, "call_expression")
            first_recursive = next((call.start_byte for call in sites
                                    if canonical(call_name(call.child_by_field_name("function"))) == name), None)
            if first_recursive is None:
                continue
            if any(canonical(call_name(call.child_by_field_name("function"))) in partitions
                   for call in sites if call.start_byte < first_recursive):
                return 0
            if any(loop.end_byte <= first_recursive and _partition(loop, helpers) for loop in nodes(fn, *LOOPS)):
                return 0
        # 常见显式栈快排：循环分区、压栈与出栈。只识别成员调用栈形式。
        if nodes(fn, *LOOPS) and (_partition(fn, helpers) or partitions.intersection(invoked)):
            if any(c.endswith((".push", ".push_back")) for c in invoked) and any(
                    c.endswith((".pop", ".pop_back")) for c in invoked):
                return 0
    return 1


def _heap_adjust(fn, helpers=frozenset()):
    # 子结点下标计算 2*i / i*2 / i<<1 + 比较 + 元素交换/写回 + 下沉控制流。
    doubled = any(
        (text(n.child_by_field_name("operator")) == "*" and
         "2" in {compact(n.child_by_field_name("left")), compact(n.child_by_field_name("right"))})
        or (text(n.child_by_field_name("operator")) == "<<" and compact(n.child_by_field_name("right")) == "1")
        for n in nodes(fn, "binary_expression")
    )
    invoked = [canonical(item) for item in calls(fn)]
    return bool(doubled and _comparison(fn) and nodes(fn, "subscript_expression")
                and _writes_elements(fn, helpers) and
                (nodes(fn, *LOOPS) or canonical(function_name(fn)) in invoked))


def require_heap_sort(root):
    helpers = exchangers(root)
    functions = nodes(root, "function_definition")
    adjustments = {canonical(function_name(f)) for f in functions if _heap_adjust(f, helpers)}
    for fn in functions:
        loops = nodes(fn, *LOOPS)
        # 建堆循环和逐个取堆顶循环均调用同一手写调整函数；取堆顶循环交换元素。
        for helper in adjustments - {canonical(function_name(fn))}:
            build = [loop for loop in loops if helper in [canonical(item) for item in calls(loop)]]
            if len(build) >= 2 and any(_writes_elements(loop, helpers) for loop in build):
                return 0
        # 完全内联版本需要两个外层阶段，其中至少两个循环有下沉结构。
        if sum(_heap_adjust(loop, helpers) for loop in loops) >= 2 and _writes_elements(fn, helpers):
            return 0
    return 1
