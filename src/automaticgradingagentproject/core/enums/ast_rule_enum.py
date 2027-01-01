from enum import Enum


class AstRuleEnum(str, Enum):
    """AST 静态校验规则枚举（教师不可增删，只能启用/禁用并配置扣分）"""

    # ========== 专题一：线性表 + 快速排序 / 堆排序 ==========
    TOPIC1_NO_STD_SORT = "topic1.no_std_sort"
    # 禁止型：禁止直接调用 std::sort / qsort 等系统排序函数
    # 判断：不需要语义判断（AST 中检测对 std::sort / std::stable_sort / qsort 等具名库函数的调用即可，属符号级确定性检查）

    TOPIC1_REQUIRE_SELF_LINEAR_LIST = "topic1.require_self_linear_list"
    # 要求型：必须自行实现线性表结构（顺序表或链表），不得直接使用 std::vector / std::list 作为核心存储
    # 判断：混合型（绝对可判定部分：代码中是否出现 std::vector / std::list 的使用，属符号/类型层面事实，未出现即可确定满足；需语义部分：出现时是否作为核心存储、以及是否自行实现了线性表结构，必须理解代码含义）

    TOPIC1_REQUIRE_SELF_QUICK_SORT = "topic1.require_self_quick_sort"
    # 要求型：必须自行实现快速排序（含分区逻辑与递归/迭代调用）
    # 判断：需要语义判断（判断某段代码是否实现了快排，必须理解分区 + 递归/迭代的算法含义；命名不可靠）

    TOPIC1_REQUIRE_SELF_HEAP_SORT = "topic1.require_self_heap_sort"
    # 要求型：必须自行实现堆排序（含建堆与调整堆逻辑）
    # 判断：需要语义判断（判断是否实现了建堆 + 调整堆，必须理解算法含义；命名不可靠）

    # ========== 专题二：词条结构 + BST / AVL ==========
    TOPIC2_REQUIRE_TERM_STRUCT = "topic2.require_term_struct"
    # 要求型：必须定义词条结构体（含词条 key 与释义/数据字段）
    # 判断：混合型（绝对可判定部分：是否存在 struct/class 定义及其成员列表，属声明层面事实，缺失即可确定不满足；需语义部分：成员是否分别承担词条 key 与释义/数据含义，必须理解字段语义，命名不可靠）

    TOPIC2_REQUIRE_BST_NODE_STRUCT = "topic2.require_bst_node_struct"
    # 要求型：必须定义 BST 节点结构（含左右孩子指针）
    # 判断：混合型（绝对可判定部分：是否存在含两个指向自身的指针/引用成员的结构体，属类型层面事实，缺失即可确定不满足；需语义部分：该结构是否确为 BST 节点而非双链表节点等其他自引用结构，必须理解代码含义）

    TOPIC2_REQUIRE_AVL_NODE_STRUCT = "topic2.require_avl_node_struct"
    #(可选) 要求型：必须定义 AVL 节点结构（含左右孩子指针与平衡因子/高度字段）
    # 判断：混合型（绝对可判定部分：是否存在含两个自引用成员且带整型成员的结构体，属类型层面事实，缺失即可确定不满足；需语义部分：哪个整型成员承担平衡因子/高度含义，必须理解字段语义，命名不可靠）

    TOPIC2_REQUIRE_AVL_BALANCE_MAINTENANCE = "topic2.require_avl_balance_maintenance"
    #(可选) 要求型：AVL 实现必须包含平衡因子维护逻辑（旋转后更新平衡因子/高度）
    # 判断：需要语义判断（旋转后是否正确维护平衡因子/高度，必须理解控制流与算法意图）

    TOPIC2_NO_STD_MAP_AS_CORE = "topic2.no_std_map_as_core"
    # 禁止型：禁止直接使用 std::map / std::set 作为 BST/AVL 核心实现替代
    # 判断：混合型（绝对可判定部分：代码中是否出现 std::map / std::set 的使用，属符号/类型层面事实，未出现即可确定满足；需语义部分：出现时是否作为 BST/AVL 的核心实现替代，必须理解代码角色，辅助用途不应扣分）

    # ========== 专题三：图 + Dijkstra + 排序 ==========
    TOPIC3_REQUIRE_ADJACENCY_LIST = "topic3.require_adjacency_list"
    # 要求型：必须使用邻接表存储图（节点含边表/邻接点集合）
    # 判断：需要语义判断（判断图的存储方式是否为邻接表，必须理解节点含边表/邻接点集合的含义；结构体是否含指针或容器成员虽可绝对检测，但过于宽泛，无法据此认定邻接表）

    TOPIC3_REQUIRE_SELF_DIJKSTRA = "topic3.require_self_dijkstra"
    # 要求型：必须自行实现 Dijkstra 算法（含距离数组初始化、松弛、选最小未访问点）
    # 判断：需要语义判断（判断是否实现了 Dijkstra，必须理解距离初始化、松弛、选最小未访问点等算法含义；命名不可靠）

    TOPIC3_REQUIRE_SELF_QUICK_SORT = "topic3.require_self_quick_sort"
    # 要求型：排序逻辑中快速排序必须自行实现
    # 判断：需要语义判断（判断某段代码是否实现了快排，必须理解分区 + 递归/迭代的算法含义；命名不可靠）

    TOPIC3_REQUIRE_SELF_MERGE_SORT = "topic3.require_self_merge_sort"
    # 要求型：排序逻辑中归并排序必须自行实现
    # 判断：需要语义判断（判断是否实现了归并排序，必须理解分治 + 合并的算法含义；命名不可靠）

    TOPIC3_NO_STD_SORT = "topic3.no_std_sort"
    # 禁止型：禁止直接调用 std::sort / qsort 等系统排序函数替代自行实现
    # 判断：不需要语义判断（AST 中检测对 std::sort / std::stable_sort / qsort 等具名库函数的调用即可，属符号级确定性检查）