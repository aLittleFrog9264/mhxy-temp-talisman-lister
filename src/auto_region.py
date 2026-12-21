"""摆摊界面「第一个道具的价格」位置 —— **写死成常量**，程序不再现算。

2026-11-09 用户明确要求：
    「你不用把定位的逻辑写到程序里面，每次打开软件都要先计算位置再识别，
      耽误时间。你直接把相对位置写死到程序里，命名成第一个道具的价格。」

他给了 1920×1136 的摆摊界面截图（就是抓到的客户区图），并指出左上角第一格
「单价 ⊙38.690」里数字所在的位置。本模块把这个位置写成 `PRICE_FIRST_ITEM_BOX`，
识别时直接按比例裁一小块 —— 实测 9ms 出结果。

为什么不再自动找（旧 `find_price_rect` 已删）：
  * 要 0.85 秒扫全图，且必须画面停在摆摊界面；
  * 容易认错——用户实测被定位到主界面的「刷新流程已录制…」和聊天框
    「已消耗18.67」，之后 12 轮读价全部失败；
  * 摆摊界面布局是写死的，算一次就够，没有每次都算的道理。

坐标口径：**客户区比例**。2026-11-09 实测这个客户端（`mytabctrl_x64r.exe`，
窗口类 `__my_tabctrl_winclass_*`）GetWindowRect == GetClientRect（1924×1139），
连顶部标签栏一起算客户区，所以**不减标题栏**；比例按抓到的那张客户区图算，
窗口移动或等比改大小都不用重新定位。
"""
from __future__ import annotations

import random

from typing import Any, Callable, Dict, Optional, Sequence, Tuple

import numpy as np

import lister_geom
import scene_geom

# 检测档次：只给 `scan_text`（兜底找「动态验证」弹窗）用
DET_SIDE = 960

# 用户截图（= 抓到的客户区图）的基准尺寸。
# 注意：这个客户端的顶部标签栏（「鹤鹭沾云 ×」那一行 56px）**在客户区内**，
# 不能像普通窗口那样减掉标题栏——2026-11-09 实测 GetWindowRect 与
# GetClientRect 完全一致（1924×1139），截图 1920×1136 是它的等比版本。
CLIENT_BASE_W = 1920
CLIENT_BASE_H = 1136

# ★★ 游戏「画面区」（2026-12-05 新增，解决聊天面板把窗口撑宽后的整体错位）
#
# 用户 2026-12-05 给了两张对比图（聊天面板关 / 开），逐像素量出来：
#
#   状态          客户区(截图)   宽高比   标签栏   画面区右边界   画面区宽高比
#   面板关         1893×1122     1.687    ≈55      1893（占满）   1.774
#   面板开         1920×854      2.248    ≈43      1441           1.777
#
# 结论（两条硬事实）：
#   ① **画面区恒 16:9，锚定左上**；标签栏恒占客户区高度的 4.93%
#      （56/1136、43/854、55/1122 三个尺寸一致），所以画面区宽度只能由高度推：
#      `scene_w = (client_h − tab) × 16/9`，实测反算 1443 / 1897，误差 2~4px。
#   ② 聊天面板是**追加在右边的宽度**（本机实测客户区 2563×1140，比 1.69 那版
#      多出 686px，正好是面板），画面区本身没有被拉伸。
#
# 所以内置常量（按 1920×1136「面板关」那版量的）本质是**画面区比例**，
# 不是整窗比例——之前拿整窗宽度还原，面板一开就被横向拉宽 25%：
#   第一格价格框 892~1048 实际落在 671~789（读到隔壁格的 42,177）；
#   刷新「摆摊」1475~1538 实际落在 1107~1154（整窗还原会点到聊天面板上）。
#
# 纵向不用改：`ry × client_h` 与「减标签栏再按 1080 缩放」在代数上恒等
# （1080 = 1136 − 56），所以本次只动 x 一维，y 一个像素都不变。
TAB_BAR_RATIO = 56.0 / 1136.0      # 顶部标签栏占客户区高度（三尺寸实测 4.9~5.0%）
SCENE_ASPECT = 16.0 / 9.0          # 画面区宽度 ÷ 高度
# 画面区宽度比整窗窄了 **15% 以上** 才认为「右侧停着聊天面板」。
# 为什么要这条死区：面板要么不在（占 0），要么就是一块实打实的面板（本机实测
# 吃掉整窗 24.8%，最小也 ≥20%），不存在「只吃掉 5%」的形态；而标签栏高度是
# 取整量出来的，1920×1122 / 1920×1134 这类真实客户区会凭空差 4~24px（0.2%~1.25%），
# 最大化到 16:9 屏幕（2560×1440）也只差 3.9%——都不能当成面板，否则整幅图左移。
SCENE_DOCK_EPS = 0.15

# ★★ 第一个道具的价格（客户区像素，左上角为原点）
#
#    **格子里的排版跟道具种类绑死**（2026-11-23 用户口径，原话：
#    「就是没那个购买确认页面的都不会有单价两个字」「你可以直接在工具里面
#      根据道具的标签区分 OCR 的位置，旧的还是旧的位置，不要影响耗时」）：
#
#      * 有购买确认页的道具（神兜兜 / 无量经·精华 / 汇灵盏·精华…）：
#          「单价」两个字 + 金币图标 + 数字 → 数字被顶到右边，用 `PRICE_FIRST_ITEM_BOX`；
#      * 没有购买确认页的道具（黄金剑 / 星云杖 / 金刚石…）：
#          **没有「单价」**，金币图标和数字整体左移约 60px → 用 `PRICE_FIRST_ITEM_BOX_DIRECT`。
#
#    2026-11-23 的事故就是这么来的：那天只有一套框（照「单价 ⊙38,690」圈的），
#    左沿 892 正好卡在「没有单价」那类数字的**右边**，整串数字落在框外，
#    `recognize_line` 读到空串 → 界面一直是「识别到价格 —」，一次都不买
#    （10:49 星云杖 20 轮全 `empty_text`，同一分钟后换成叠放类道具 26/26 正常）。
#    拿留档原图逐帧复核（同一帧，两套框各识别一遍）：
#      星云杖 400    → 旧框 '0'(0.296 低分)  无单价框 '400'(1.000)
#      黄金剑 350    → 旧框 ''(空串 0.000)   无单价框 '350'(1.000)
#      金刚石 18,943 → 旧框 只剩尾部          无单价框 '18,943'
#      神兜兜 38,342 → 旧框 '38,342'(0.922)  照旧用旧框
#
#    **两套框都是常量、都是按比例还原、每轮只裁一块**：走哪套由道具标签
#    （`ItemQuote.confirm_page`）决定，在起播那一刻定好，不额外接一次 OCR，
#    不多一次截屏 —— 耗时与只有一套框时一样（见 `RushPage._price_region_active`）。
#
#    边界是量出来的，不是估的：
#      * 「无单价」那类的数字起点：1510 宽客户区实测 659、1920 宽客户区实测 845
#        （换算到 1920 基准 838~845），所以左沿取 828，留 10~17px 余量；
#      * 图标里的「50级」在 726~783，左沿 828 碰不到它（否则会读成 50350）；
#      * 右沿 1048 装得下 7 位数（1,774,444），第二格价格条约从 1071 起，碰不到；
#      * 上下两套一致（数字在 443~471 那一行），所以只差左边。
PRICE_FIRST_ITEM_BOX = (892, 437, 1048, 479)          # 有确认页：数字前面有「单价」
PRICE_FIRST_ITEM_BOX_DIRECT = (828, 437, 1048, 479)   # 直接成交：没有「单价」，整体左移

Rect = Tuple[int, int, int, int]


def box_to_ratio(
    box: Rect,
    img_w: int = CLIENT_BASE_W,
    img_h: int = CLIENT_BASE_H,
    *,
    src: str = "fixed",
    alt43: Optional[Dict[str, float]] = None,
) -> Dict[str, Any]:
    """客户区像素矩形 → 客户区比例（0~1）。

    `alt43`（2026-12-21，摆符 4:3 支持）：传了它就是「scene-aware 区域」——
    除原有 rx/ry/rw/rw 外再存两套**画面区相对比例**：
      * `scene169`：16:9 画面区基准（1920×1080，y 已扣基准标签栏 56）；
      * `alt43`   ：4:3 独立标定的画面区基准（1536×1152，见 `lister_geom.py`）。
    `from_ratio()` 见到带 `alt43` 的区域会走 `from_ratio_scene()` 按当前窗口
    实际比例还原（16:9 带/不带标签栏、4:3 带/不带标签栏、侧边聊天面板都适配，
    9:16 等未标定比例返回 None 拒绝抓图）。**没传 `alt43` 的老区域口径一个
    字节都不变**，其它功能（抢非珍 / 抢公示 / 记账…）不受影响。
    """
    x0, y0, x1, y1 = box
    w = float(img_w) or 1.0
    h = float(img_h) or 1.0
    out: Dict[str, Any] = {
        "mode": "win",          # 客户区相对坐标（区别于老的绝对像素框）
        "src": src,             # fixed = 内置写死；manual = 用户手动框选
        "rx": x0 / w,
        "ry": y0 / h,
        "rw": (x1 - x0) / w,
        "rh": (y1 - y0) / h,
    }
    if alt43:
        sx, sy, sw, sh = scene_geom.baseline_to_content(box, img_w, img_h)
        out["scene169"] = {"rx": sx, "ry": sy, "rw": sw, "rh": sh}
        out["alt43"] = dict(alt43)
    return out


# 第一个道具的价格（比例形式，程序里默认就用它）
PRICE_FIRST_ITEM: Dict[str, Any] = box_to_ratio(PRICE_FIRST_ITEM_BOX)
# 「直接成交」那类道具（格子里没有「单价」两个字）的价格框
PRICE_FIRST_ITEM_DIRECT: Dict[str, Any] = box_to_ratio(PRICE_FIRST_ITEM_BOX_DIRECT)


def price_first_item_region(direct: bool = False) -> Dict[str, Any]:
    """返回内置价格的区域副本（别让调用方改到常量本体）。

    direct=True 表示这趟抢的道具**没有购买确认页**——那种格子里的价格前面
    没有「单价」两个字，数字整体左移，要用左边那套框（见上面常量说明）。
    """
    return dict(PRICE_FIRST_ITEM_DIRECT if direct else PRICE_FIRST_ITEM)


# ★★ 摆摊界面第一格道具的「名称」（2026-11-20 买错道具事故后新增）
#
# 事故：用户在工具里选了「神兜兜」，游戏摆摊第一格却是「无量经·精华」25,126，
# 目标价 31,000，程序只按价格判定，直接买下了高价无量经。
# 现在**每轮起播前**会连续 OCR 这一行多次，和选中的道具名比对；不一致或
# 读不出 → 直接刹车，本轮一次都不刷新（2026-11-2x 用户口径）。
#
# 区域（客户区像素，1920×1136 基准）：
#   x 795 ~ 1000：从图标右侧起，避开数量角标（755~790），右边界停在第二格前；
#                 名字再长（「七宝玲珑灯·精华」）也装得下，又不会把第二格卷进来。
#   y 402 ~ 445 ：只包住名称那一行；下沿 445 刻意停在「单价」行（约 447）之前，
#                 避免把价格数字读进名字里。
# 2026-11-20 用 12 张真实命中截图实测（无量经·精华 / 神兜兜 / 汇灵盏·精华 /
# 七宝玲珑灯·精华 / 附灵玉·精华），recognize_line 置信 0.958~0.997，全部读对。
# 另：paid 成交图里盖着购买确认界面，这个框会读到弹窗文字——但本框只在
# **起播之前**的名称校验阶段用，成交图不参与对齐。
NAME_FIRST_ITEM_BOX = (795, 402, 1000, 445)
NAME_FIRST_ITEM: Dict[str, Any] = box_to_ratio(NAME_FIRST_ITEM_BOX)


def name_first_item_region() -> Dict[str, Any]:
    """摆摊界面第一格「道具名」的默认区域（客户区比例）。"""
    return dict(NAME_FIRST_ITEM)


# ★★ 摆摊界面第一格道具的「数量」角标（2026-11-17 新增，给「数量为1不购买」用）
#
# 游戏里每格道具图标的右下角印着数量：**白字 + 深描边**，直接压在图标画上
# （没有底色块——用户截图里的红色方块是他自己手绘的示意框，不是游戏元素）。
# 六张 1920×1132 客户区截图实测（神兜兜 8 / 无量经 1 / 附灵玉 1 各两遍 + 第二格 30）：
#     数字白芯 y 448~468（约 20px 高）；个位数字右缘 x≈783（右对齐于图标槽角）。
# 与 PRICE_FIRST_ITEM_BOX 同样**写死**、同样走客户区比例（from_ratio 还原），
# 窗口移动或等比缩放都不需要重新定位。
# 框刻意放宽：左边留到 755（装得下 2~3 位数，数字向左生长）、右边到 790
# （再多就碰到「单价」行左侧留白），上下各留 4~6px 余量。
QTY_FIRST_ITEM_BOX = (755, 444, 790, 472)
QTY_FIRST_ITEM: Dict[str, Any] = box_to_ratio(QTY_FIRST_ITEM_BOX, 1920, 1132)


def qty_first_item_region() -> Dict[str, Any]:
    """摆摊界面第一格「数量」角标的默认区域（客户区比例）。"""
    return dict(QTY_FIRST_ITEM)


# ★★ 购买确认界面里的「单价」（2026-11-09 实机定位，客户区像素等比换算）
#
# 用户 2026-11-09 口径：**花钱的判定放在这个购买确认界面里**——
#   「购买的时候会出现这个页面，你在这里识别就行，如果低于设置的价格，
#     播放完（即购买），反之取消。」
#
# 实测口径（当时客户区 1835×1089，DPI 1.5）：单价行含金币图标占
#   818,688 ~ 976,746（158×58），recognize_line 读出 "36,502"、置信 0.996。
# 换算到本模块的 1920×1136 基准即下面这个框（比例与实测一致）。
# 为什么读「单价」而不是「总价」：总价随数量变（点「满」会拉满），
# 只有单价才是「这件东西到底多少钱」。用户明确选了单价。
DIALOG_UNIT_PRICE_BOX = (856, 718, 1021, 779)
DIALOG_UNIT_PRICE: Dict[str, Any] = box_to_ratio(DIALOG_UNIT_PRICE_BOX)


def dialog_unit_price_region() -> Dict[str, Any]:
    """购买确认界面里「单价」的默认区域（客户区比例）。"""
    return dict(DIALOG_UNIT_PRICE)


# ★★ 购买确认界面里的「总价」（2026-11-18 用户口径：拿它算数量）
#
# 用户原话：「页面有总价和单价，点了『满』按钮以后，单价 = 总价就说明数量是
# 一个。这样根据勾选，可以实现『数量为1不购买』或者『数量为1购买』的功能」。
#
# 位置怎么量出来的：同一张实拍（1952×1155，`rush_hits/2026-11-18/
# 142142_361_17734_anomaly_dialog_declined.png`）用引擎逐行扫文本行——
#   单价数字 y 742~780、总价数字 y 784~822（同一列 x 925~1037），
#   两行垂直间距 42px，换回本模块基准（1920×1122）正好是 **40px**。
# 所以总价框 = 单价框整体下移 40px，宽高同形（165×61）；实测 recognize_line
# 读出 '17,734' 置信 0.91~0.96。
#
# **用途只有一个**：勾了「购买全部」时点完「满」再读它，用「总价 ÷ 单价」
# 反推这一格还剩几个（单价 = 总价 ⇔ 只有 1 个）。判价仍然只认单价——总价随
# 数量变，不能拿来判贵贱（见上面「为什么读单价而不是总价」那段）。
DIALOG_TOTAL_PRICE_BOX = (856, 758, 1021, 819)
DIALOG_TOTAL_PRICE: Dict[str, Any] = box_to_ratio(DIALOG_TOTAL_PRICE_BOX)


def dialog_total_price_region() -> Dict[str, Any]:
    """购买确认界面里「总价」的默认区域（客户区比例）。

    与单价框**不联动**：用户手动框选单价区（`_on_dialog_region_picked`）时
    只改单价，总价恒按内置基准——两个框同宽同高、只差 40px，位置由游戏固定死，
    跟着手动框走反而会因框选偏差把数字切掉。
    """
    return dict(DIALOG_TOTAL_PRICE)


# ★★ 购买确认界面「到底弹没弹出来」的判据探针（2026-11-12 23:5x 事故后新增）
#
# 事故过程（logs/runtime_2026-11-12_23.log，23:40:46 与 23:40:50 各一次）：
# 命中了 10,437，但购买确认界面**根本没弹出来**（多半是货已被别人抢走），而代码
# 直接把「单价框那块画面」当弹窗读——读到的是弹窗背后摆摊界面第 2 行左格的
# 道具名「碧玉葫芦·精华」，OCR 出 `raw='花精化' score=0.653`，于是判「读不出」
# → 取消 → 再判「弹窗关不掉」（Esc 与点 X 都改不了这块画面）→ 停刷。用户只能
# 手动按 F9 恢复，8 个成交全发生在按 F9 之后。
#
# 判据不认弹窗的长相，认它打开时压在**整个画面**上的那层暗色遮罩。同一块探针
# （单价行左侧、弹窗之外的摆摊区域）实测平均亮度：
#     弹窗开 84.4   /   弹窗关 204.4     （差 120 级）
# 数据来源：`rush_hits/2026-11-12/131057_519_29292_lt31000_paid.png`（弹窗开着）
# 与 `234046_856_0_anomaly_dialog_declined.png`（故障时刻，弹窗没开），两张都是
# 本机 1932×1145 的同窗口截图，逐像素可比。
#
# 为什么不用单价框**内部**判断：同一组量测里单价框内部只有 190.8 / 217.6（差 27），
# 而框内像素标准差本身就有 55——摆摊格子的底色和弹窗底色都是浅米黄，分不开。
#
# 位置约束：**必须离弹窗左边缘留足距离**。实测弹窗左边缘在 x≈760（1920 基准），
# 本探针右端 680 留了 80px；扫到 x=720~780 那一档时差值已从 120 掉到 59，不能再往右。
DIALOG_MASK_PROBE_BOX = (620, 718, 680, 779)   # 与 DIALOG_UNIT_PRICE_BOX 同 y、同高
DIALOG_MASK_PROBE: Dict[str, Any] = box_to_ratio(DIALOG_MASK_PROBE_BOX)


def dialog_mask_probe_region() -> Dict[str, Any]:
    """购买确认界面「暗色遮罩」探针的默认区域（客户区比例）。

    注意：这个框**不跟随用户手动框选的单价框**（`_on_dialog_region_picked`）——
    用户框的是单价数字，弹窗本身的位置是游戏固定死的。按内置基准走，逻辑最少。
    """
    return dict(DIALOG_MASK_PROBE)


# ★★ 按钮内随机点击（2026-11-17 用户口径）
#
# 用户原话：把全自动抢非珍品的所有点击「做成点击 button 内的随机位置」——
# 每一击都落在按钮范围里、但每次的具体落点不一样，不再打同一个像素点。
#
# **范围以游戏里按钮本体的实际边界为准**（2026-11-17 用户校正：「不要以我
# 截图手动红框框起来的区域为准，而是以游戏内对应 button 实际位置为准」）。
# 红框只是示意，本模块用像素剖面 + 标尺放大图从 4 张 1920×1122 客户区截图
# 逐个量出按钮本体（截图就是客户区，比例 = 像素 ÷ 1920 ÷ 1122）：
#
#   元素            按钮本体实测（1920×1122）     与手画红框的差异
#   商会（灯笼签）   1475~1538 × 356~452          红框上下各多算了 ~9px
#   摆摊（灯笼签）   1475~1538 × 468~572          基本一致
#   第一格道具卡     683~1070 × 353~483           基本一致
#   摆摊「购买」     1253~1458 × 863~925          红框四周各大了 5~8px
#   小窗「满」圆钮   1077~1140 × 639~705          基本一致
#   小窗「购买」     968~1148 × 804~870           红框四周各大了 5~9px
#
# 量法备注：灯笼按灯笼发光体的可见边界（不含上方挂绳、不含两签之间的空隙）；
# 卡片按整行卡片面板的描边；金色按钮按按钮描边外沿；「满」按圆形按钮外沿。
#
# 交叉验证：录制文件里的实际点击点换算成比例后全部落在对应框内
# （refresh.json 两击 → 商会/摆摊；购买.json 两击 → 第一格/购买），说明
# 「拿录制点反查属于哪个按钮」是可靠的。
#
# 「满」「购买」两个旧常量（1081,656,1136,710 / 978,823,1136,877，基准
# 1920×1136）同时换成上面按按钮本体量出的框——同一批截图量出来的，口径一致。
DIALOG_QTY_FULL_BOX = (1077, 639, 1140, 705)   # 购买确认界面「满」圆钮（本体实测）
DIALOG_CONFIRM_BOX = (968, 804, 1148, 870)     # 购买确认界面「购买」（本体实测）
DIALOG_QTY_FULL: Dict[str, Any] = box_to_ratio(
    DIALOG_QTY_FULL_BOX, 1920, 1122)
DIALOG_CONFIRM: Dict[str, Any] = box_to_ratio(
    DIALOG_CONFIRM_BOX, 1920, 1122)

# 录制点会被随机化覆盖的按钮框（客户区比例）。`random_click_point()` 拿
# 「这一击的坐标」反查它落在哪个框里，命中就改点框内的随机位置。
RANDOM_CLICK_BOXES: Dict[str, Dict[str, Any]] = {
    "market_shanghui": box_to_ratio((1475, 356, 1538, 452), 1920, 1122),
    "market_baitan": box_to_ratio((1475, 468, 1538, 572), 1920, 1122),
    "stall_cell1": box_to_ratio((683, 353, 1070, 483), 1920, 1122),
    "stall_buy": box_to_ratio((1253, 863, 1458, 925), 1920, 1122),
    "dialog_confirm": dict(DIALOG_CONFIRM),
    "dialog_qty_full": dict(DIALOG_QTY_FULL),
}

# 反查时的匹配容差（客户区比例）。录制点是按钮中心附近，离框边远；
# 0.008 ≈ 1122 高时 9px，足够吸收录制/换算的舍入，又不至于把相邻按钮
# （商会与摆摊之间的间隙约 0.004）认混——真撞上重叠时按「离框中心最近」取。
RANDOM_MATCH_TOL = 0.008
# 随机落点相对框边留的白（各边收缩比例）：避开按钮描边/阴影，
# 12% 对 60px 的按钮也还有 ~45px 的活动范围。
RANDOM_INSET = 0.12


def _center_of(region: Dict[str, Any], client: Rect) -> Optional[Tuple[int, int]]:
    """客户区比例 → 屏幕物理像素的中心点；解析不了返回 None。"""
    rect = from_ratio(region, client)
    if not rect:
        return None
    x0, y0, x1, y1 = rect
    return ((x0 + x1) // 2, (y0 + y1) // 2)


def dialog_qty_full_point(client: Rect) -> Optional[Tuple[int, int]]:
    """购买确认界面「满」按钮的屏幕物理坐标（当前客户区还原）。"""
    return _center_of(DIALOG_QTY_FULL, client)


def dialog_confirm_point(client: Rect) -> Optional[Tuple[int, int]]:
    """购买确认界面「购买」按钮的屏幕物理坐标（当前客户区还原）。"""
    return _center_of(DIALOG_CONFIRM, client)


def _ratio_of_point(client: Rect, x: float, y: float) -> Optional[Tuple[float, float]]:
    """屏幕物理坐标 → **画面区**比例（0~1）；客户区异常时返回 None。

    与 `from_ratio` 同一套口径（2026-12-05）：x 除以画面区宽度。这样录制点
    落在聊天面板上时得到的比例 > 1，反查不到任何按钮框，`random_click_point`
    就原样返回，不会把随机落点摇到面板里。
    """
    try:
        cx0, cy0, cx1, cy1 = (float(v) for v in client)
    except (TypeError, ValueError):
        return None
    ch = cy1 - cy0
    if cx1 - cx0 < 16 or ch < 16:
        return None
    view = scene_view(tuple(int(v) for v in client))
    if view is None:
        return None
    vw = float(view[2] - view[0])
    if vw < 8:
        return None
    return ((x - view[0]) / vw, (y - cy0) / ch)


def _match_random_box(rx: float, ry: float) -> Optional[Tuple[str, Dict[str, Any]]]:
    """反查「这个比例点落在哪个可随机化的按钮框里」。

    命中条件：点落在框向外扩 `RANDOM_MATCH_TOL` 的范围内；多个框同时命中时
    取「框中心离点最近」的那个（商会/摆摊两签之间间隙小于 2×容差，靠这个分开）。
    """
    best = None
    best_d = None
    for name, region in RANDOM_CLICK_BOXES.items():
        try:
            bx0, by0 = float(region["rx"]), float(region["ry"])
            bx1 = bx0 + float(region["rw"])
            by1 = by0 + float(region["rh"])
        except (KeyError, TypeError, ValueError):
            continue
        if not (bx0 - RANDOM_MATCH_TOL <= rx <= bx1 + RANDOM_MATCH_TOL
                and by0 - RANDOM_MATCH_TOL <= ry <= by1 + RANDOM_MATCH_TOL):
            continue
        cx, cy = (bx0 + bx1) / 2.0, (by0 + by1) / 2.0
        d = (cx - rx) ** 2 + (cy - ry) ** 2
        if best_d is None or d < best_d:
            best, best_d = (name, region), d
    return best


def random_point_in_region(
    region: Dict[str, Any],
    client: Rect,
    inset: float = RANDOM_INSET,
) -> Optional[Tuple[int, int]]:
    """客户区比例区域 → 框内（四边各收缩 inset）的**均匀随机**屏幕物理点。

    `random` 在导入时已就绪；纯计算，不碰 win32，方便测试。解析失败返回 None。
    """
    rect = from_ratio(region, client)
    if not rect:
        return None
    x0, y0, x1, y1 = rect
    mx = int(round((x1 - x0) * inset))
    my = int(round((y1 - y0) * inset))
    if x1 - x0 - 2 * mx < 4 or y1 - y0 - 2 * my < 4:
        # 框太小（窗口不对/客户区异常）就别乱缩了，取中心
        return ((x0 + x1) // 2, (y0 + y1) // 2)
    return (
        random.randint(x0 + mx, x1 - mx),
        random.randint(y0 + my, y1 - my),
    )


def random_click_point(
    client: Rect,
    x: int,
    y: int,
    inset: float = RANDOM_INSET,
) -> Tuple[int, int]:
    """把一击的坐标换成「所属按钮框内」的随机位置；认不出按钮就原样返回。

    这是 `_play()` 每一击发出前调用的入口：录制点只用来**认按钮**
    （反查 RANDOM_CLICK_BOXES），真正点下去的位置每次都重新摇——
    同一个按钮连点多次也不会落在同一个像素上。
    """
    ratio = _ratio_of_point(client, x, y)
    if not ratio:
        return int(x), int(y)
    hit = _match_random_box(ratio[0], ratio[1])
    if not hit:
        return int(x), int(y)
    got = random_point_in_region(hit[1], client, inset=inset)
    return (int(x), int(y)) if not got else (int(got[0]), int(got[1]))


# ---- 购买确认界面右上角 X（2026-11-17：从「打中心点」改成「中心附近随机」）
#
# 旧的固定比例（2026-11-12 在 1932×1144 客户区实点验证过：管理员权限下一点即关）
# 保留作锚点——2026-11-17 的 1920×1122 截图上 X 圆钮（1113~1177 × 263~323）
# 也能套住它换算出的点，说明锚点仍准；只是不能再每次都打同一个像素。
DIALOG_CLOSE_X_RX = 0.59564
DIALOG_CLOSE_X_RY = 0.27089
# 随机抖动半径（客户区像素，按 1920×1136 基准；窗口等比缩放时跟着 from_ratio 走）
# X 圆钮直径约 60px，±12/±9 保证怎么摇都在按钮里。
DIALOG_CLOSE_X_JITTER_X = 12
DIALOG_CLOSE_X_JITTER_Y = 9


def dialog_close_x_point(client: Rect) -> Optional[Tuple[int, int]]:
    """购买确认界面右上角 X 的随机落点（锚点比例 + 抖动）；解析失败返回 None。

    锚点比例是**画面区比例**（2026-12-05 统一口径）：聊天面板开着时窗口变宽，
    按整窗宽度放大会把 X 摇到面板上，小窗就关不掉了。
    """
    try:
        cx0, cy0, cx1, cy1 = (int(v) for v in client)
    except (TypeError, ValueError):
        return None
    cw, ch = cx1 - cx0, cy1 - cy0
    if cw < 16 or ch < 16:
        return None
    view = scene_view(client)
    if view is None:
        return None
    vx0, _vy0, vx1, _vy1 = view
    sw = float(vx1 - vx0)
    if sw < 8:
        return None
    x = vx0 + int(DIALOG_CLOSE_X_RX * sw)
    y = cy0 + int(DIALOG_CLOSE_X_RY * ch)
    # 抖动按当前画面区大小缩放（小窗口时别把点摇出按钮）
    sx = max(1, int(round(DIALOG_CLOSE_X_JITTER_X * sw / 1920.0)))
    sy = max(1, int(round(DIALOG_CLOSE_X_JITTER_Y * ch / 1136.0)))
    return (x + random.randint(-sx, sx), y + random.randint(-sy, sy))


# ---- 购买确认界面左下角「取消」按钮（2026-11-20 20:1x 新增，作为 X 之后的第二目标）
#
# 为什么还要这个：X 是颗直径约 30px 的小红圈，位置全靠比例锚点；窗口非等比缩放、
# 或界面小改版时可能点偏。而「取消」是一颗 ~170×55 的宽按钮，同样的比例偏差下
# 仍然能落在按钮里，且语义完全一样（关掉小窗、不花钱）。
#
# 坐标来源：`logs/rush_anomaly/2026-11-20/142305_842_0_anomaly_list_unread.png`
# （1955×1157）实测，「取消」按钮像素范围 x 792~965 / y 831~886，
# 取中心 (878, 864) → 比例 (0.449104, 0.746759)。
# 与 X 同一套基准（X 的锚点在这张图上换算出 (1164,313)，实测红圆中心 ≈(1167,308)，
# 偏差 5px 以内，说明基准一致）。
DIALOG_CANCEL_RX = 0.449104
DIALOG_CANCEL_RY = 0.746759
DIALOG_CANCEL_JITTER_X = 10
DIALOG_CANCEL_JITTER_Y = 6


def dialog_cancel_point(client: Rect) -> Optional[Tuple[int, int]]:
    """购买确认界面「取消」按钮的随机落点（锚点比例 + 抖动）；解析失败返回 None。

    与 X 同一口径：锚点与抖动都按**画面区**宽度算（2026-12-05）。
    """
    try:
        cx0, cy0, cx1, cy1 = (int(v) for v in client)
    except (TypeError, ValueError):
        return None
    cw, ch = cx1 - cx0, cy1 - cy0
    if cw < 16 or ch < 16:
        return None
    view = scene_view(client)
    if view is None:
        return None
    vx0, _vy0, vx1, _vy1 = view
    sw = float(vx1 - vx0)
    if sw < 8:
        return None
    x = vx0 + int(DIALOG_CANCEL_RX * sw)
    y = cy0 + int(DIALOG_CANCEL_RY * ch)
    sx = max(1, int(round(DIALOG_CANCEL_JITTER_X * sw / 1920.0)))
    sy = max(1, int(round(DIALOG_CANCEL_JITTER_Y * ch / 1136.0)))
    return (x + random.randint(-sx, sx), y + random.randint(-sy, sy))


# ★★ 上架界面（我的摊位 → 点道具 → 上架 弹出的那个小窗，2026-11-14 新增）
#
# 用途：`docs/需求-道具当日价.md` —— 让工具记住「这件道具今天的各档推荐价是多少」。
# 用户在游戏里点「推荐价格」下面那些档位按钮（-10% / -20% / -40% / -50% …），
# 工具只读不点，读到两处：
#   ① 「单价」行里的数字（点完推荐价后就变成那个档位的价）；
#   ② 单价下面那行红字 `推荐价格-20%` / `推荐价格-40%`——用它判「这一帧是哪一档」，
#      比按数值大小猜稳得多。
#
# 坐标来源：用户 2026-11-14 给的两张 1920×1136 客户区截图（分别停在 -20% 与 -30%），
# 用本项目的 `OcrEngine.recognize_line(precise)` 逐框实测：
#
#   框                            截图A(-20%)        截图B(-30%)      用途
#   (1148, 654, 1312, 716)        '20,890' 1.00      '18,279' 1.00    单价数字
#   (1120, 702, 1290, 738)        '推荐价格-20%' 1.00 '推荐价格-30%' 1.00  档位红字
#   (1075, 310, 1250, 370)        '无量经·精华' 1.00  '无量经·精华' 1.00   道具名
#   (1185, 838, 1335, 890)        '本服上架' 1.00    '本服上架' 1.00    界面在不在
#
# 单价框刻意取宽的：窄框 (1180,660,1280,706) 也能读对，但百万级价位（`1,234,567`）
# 会被切掉首尾；宽框右沿 1312 仍在数值框内、碰不到右边的「＋」按钮。
# 与 `PRICE_FIRST_ITEM_BOX` 同样**写死**、同样走客户区比例（from_ratio 还原），
# 窗口移动或等比缩放都不需要重新定位。
LISTING_UNIT_PRICE_BOX = (1148, 654, 1312, 716)   # 上架界面「单价」数字
# 2026-11-14 放宽：红字不止 `推荐价格-20%` 两档，还有基价 `推荐价格`（更窄）、
# `-10%`、`+50%` 等（更长）。左右各放 20~30px，四种形态实测都读到置信 1.00。
LISTING_DISCOUNT_BOX = (1100, 698, 1330, 744)     # 「推荐价格 / -10% / -20% / +50%」红字
# 同理放宽右沿：`七宝玲珑灯·精华` 比 `无量经·精华` 长，窄框只读到「七宝玲珑灯」
# （掉后缀 → 建条目会少字）。上移 10px 是为了不把下面那行「功能：法宝进阶」带进来。
# 2026-11-15 再放宽左沿 1085 → 1055：用户在 2019×1193 的窗口下读到「量经·精华」，
# 首字「无」被切掉。名字在框里是**居中**的，窗口一变大（或标签栏吃掉高度导致非等比
# 缩放），左沿按比例放大后就会压到字上。左沿退到 1055（基准图里文字最左约 1075），
# 右侧最长的 `七宝玲珑灯·精华` 中心约 1212、左起约 1108，仍在框内。
LISTING_ITEM_NAME_BOX = (1055, 300, 1350, 352)    # 上架界面顶部的道具名
LISTING_ALIVE_BOX = (1185, 838, 1335, 890)        # 「本服上架」按钮 → 界面在场

# 上架界面在场判据认这段字（OCR 读 `本服上架` 置信 1.000）。与 `stall_watch`
# 的「必须含某几个字」同一套思路：不做像素比对，认字更抗换肤/亮度变化。
LISTING_ALIVE_WORD = "本服上架"

LISTING_UNIT_PRICE: Dict[str, Any] = box_to_ratio(LISTING_UNIT_PRICE_BOX)
LISTING_DISCOUNT: Dict[str, Any] = box_to_ratio(LISTING_DISCOUNT_BOX)
LISTING_ITEM_NAME: Dict[str, Any] = box_to_ratio(LISTING_ITEM_NAME_BOX)
LISTING_ALIVE: Dict[str, Any] = box_to_ratio(LISTING_ALIVE_BOX)


def listing_unit_price_region() -> Dict[str, Any]:
    """上架界面「单价」数字的默认区域（客户区比例）。"""
    return dict(LISTING_UNIT_PRICE)


def listing_discount_region() -> Dict[str, Any]:
    """上架界面「推荐价格-20% / -30%」红字的默认区域（客户区比例）。"""
    return dict(LISTING_DISCOUNT)


def listing_item_name_region() -> Dict[str, Any]:
    """上架界面道具名的默认区域（客户区比例）。"""
    return dict(LISTING_ITEM_NAME)


def listing_alive_region() -> Dict[str, Any]:
    """上架界面存在性探针（「本服上架」按钮）的默认区域（客户区比例）。"""
    return dict(LISTING_ALIVE)


def looks_like_listing(text: str) -> bool:
    """这段文字能不能证明「上架界面开着」。

    宽容匹配：OCR 偶尔把「本服上架」读成「本服上架」以外的字形（少一笔、多一勾），
    所以只要含 `上架` 两个字就认——红字「推荐价格」与「本服上架」是两个不同位置，
    单价框附近不会出现「上架」二字，误判风险极低。
    """
    s = str(text or "").replace(" ", "")
    return LISTING_ALIVE_WORD in s or "上架" in s


# ★★ 摆摊界面「我的摊位 N/M」的计数（2026-11-10 用户提供的 1920×1136 纯画面）
#
# 用户要的是「摊位摆满就自动停止回放」：普通摊 8 格、扩充后 16 格，
# 只有 `8/8` 和 `16/16` 是满的。判定见 `stall_watch.py`。
#
# **必须两处都认**（2026-11-10 用户指出，实测确认）：这行计数在两个页面状态
# 下位置不同，只认一处会有一半时间读不到——
#   ① 摆摊界面（没点上架）：计数是面板的标题行，客户区 (456,366)-(622,403)；
#   ② 上架弹窗打开：面板标题被弹窗盖住，计数改由**弹窗左上角徽标**显示，
#      客户区 (518,243)-(681,280)（`9/16` 量得；`8/8` 时 `526,246-674,279`，
#      文字大致以 x≈600 居中，所以框要留足两侧余量）。
# 实测：用面板框去套购买确认界面只读到「我的」（缺「摊位」），用购买确认界面的框去套摆摊界面
# 读成 'Th'；靠 `stall_watch` 的锚点规则（必须含「摊」「位」）即可自动分辨，
# 两处交叉误判为 0。
#
# 位置来源：把用户给的客户区图（1920×1136，与本模块基准同尺寸）交给项目自带
# 的 OCR 引擎做检测，取该行文本的包围盒再留白。实测读 `我的摊位8/8`、
# `我的摊位9/16` 置信均 1.000、单次 10~20ms。
# 与 PRICE_FIRST_ITEM_BOX 同样**写死**、同样走客户区比例：窗口移动或等比
# 缩放由 from_ratio() 还原，不做任何运行时定位。
STALL_COUNT_BOX = (450, 360, 640, 408)          # ① 16:9 摆摊界面板标题行
STALL_COUNT_DIALOG_BOX = (496, 236, 700, 292)   # ② 16:9 上架弹窗左上角徽标
# 4:3 实拍（2026-12-17，1536×1209 = 1152 画面 + 57 标签栏）标定：两框 OCR 均读出
# 「我的摊位1/8」置信 1.0；与 16:9 一样是独立标定、不是等比缩放。
# 2026-12-21：摆符 4:3 支持 —— 这两块走 scene-aware 还原（带 alt43 的区域）。
STALL_COUNT: Dict[str, Any] = box_to_ratio(
    STALL_COUNT_BOX,
    alt43=lister_geom.content_region("4:3", "stall_panel"),
)
STALL_COUNT_DIALOG: Dict[str, Any] = box_to_ratio(
    STALL_COUNT_DIALOG_BOX,
    alt43=lister_geom.content_region("4:3", "stall_dialog"),
)


def stall_count_region() -> Dict[str, Any]:
    """摆摊界面里「我的摊位 N/M」（面板标题行）的区域副本（客户区比例）。"""
    return dict(STALL_COUNT)


def stall_count_dialog_region() -> Dict[str, Any]:
    """上架弹窗里「我的摊位 N/M」（弹窗徽标）的区域副本（客户区比例）。"""
    return dict(STALL_COUNT_DIALOG)


# ★★ 摆摊界面「还在不在」的三个锚点（2026-11-14 用户要求）
#
# 起因：读价框落在屏幕水平中心带，「游戏里居中弹出的浮动提示条」会横穿第一格
# 单价（5 张样本：`013024_472` 倒地损耐久 / `013521_768` 护镖成功 /
# `013927_574` 获得了 120000 / `013959_393` 强盗搜出藏宝图 / `000052_223`
# 盈福经验）。读价因此失败，但**摆摊界面本身好好的**。用户 2026-11-14 口径：
# 「这种情况继续刷新就行，不用停」。要分清「遮挡」与「画面真的跑偏了」，
# 就需要一个跟价格区无关、又能证明摆摊界面在场的锚点。
#
# 三条候选按**抗遮挡程度**排序（调用方短路求值，读到一条就算在场）：
#   ① 顶部页签行：我要购买 / 我要出售 / 公示物品。位于面板上沿，浮动提示条在
#      屏幕中部（客户区 y≈0.42~0.57），盖不到它；人机验证窗口也只在左边缘擦到。
#   ② 搜索行：🔍 搜索。同样在面板上半部，位置比页签低一点。
#   ③ 底部「N/M + 关注 + 购买」行：**会被底部活动横幅整条盖住**——2026-11-14
#      用户给的截图里「天命之弈 12:00开启」横幅正好压住「关注」按钮，所以它
#      只能排第三顺位，不能当唯一判据。
#
# 坐标来源：把三类样本（遮挡 / 人机验证 / 活动横幅）按 1932×1145 与 1920×1136
# 两种尺寸统一后逐框裁剪目视核对，文字均完整落在框内、四周留 6px 以上余量。
# 与 `PRICE_FIRST_ITEM_BOX` 同样**写死**、同样走客户区比例：窗口移动或等比
# 缩放由 `from_ratio()` 还原，运行时不定位。
STALL_ALIVE_TOP_TABS_BOX = (450, 292, 900, 352)   # ① 我要购买 / 我要出售 / 公示物品
STALL_ALIVE_SEARCH_BOX = (455, 356, 900, 414)     # ② 🔍 搜索
STALL_ALIVE_BOTTOM_BOX = (820, 886, 1420, 978)    # ③ N/M + 关注 + 购买

STALL_ALIVE_TOP_TABS: Dict[str, Any] = box_to_ratio(STALL_ALIVE_TOP_TABS_BOX)
STALL_ALIVE_SEARCH: Dict[str, Any] = box_to_ratio(STALL_ALIVE_SEARCH_BOX)
STALL_ALIVE_BOTTOM: Dict[str, Any] = box_to_ratio(STALL_ALIVE_BOTTOM_BOX)


def stall_alive_regions() -> list:
    """摆摊界面在场锚点（客户区比例），**已按抗遮挡程度排序**。

    调用方按顺序短路：读到第一条就算「界面还在」，后面的不必再读。
    """
    return [
        dict(STALL_ALIVE_TOP_TABS),
        dict(STALL_ALIVE_SEARCH),
        dict(STALL_ALIVE_BOTTOM),
    ]


# ★★ 「商会」反锚点：底栏左侧的「拥有 / 花费」（2026-11-20 新增）
#
# 为什么要它：刷新动作的中间态画面是**商会**面板，它的顶部同样是「我要购买 /
# 我要出售」、底栏同样有「购买」，与 `price_ocr.STALL_PANEL_WORDS` 完全撞词，
# `_stall_panel_alive()` 因此判 True → 被当成「摆摊被浮动提示挡住」→ 触发遮挡
# 盲买，两击打在商会的「购买」上（`logs/runtime_2026-11-20_14.log` 14:23:05）。
#
# 判据只挑**商会独占**的「花费」二字（摆摊底栏这里是金额，没有这两个字）。
#
# **2026-11-20 20:0x 修正框尺寸**：原先取 (500,886,900,978) 一条长框，想连
# 「拥有 4,735,664 ＋ 花费」一起读——实测**反而读不出「花费」**：框里混进
# 「拥有 / 金额 / ＋ / 金币图标」，1955×1157 客户区上 OCR 出来是
# `'4.735,04花贵'`（`费` 被右边的金币图标带成 `贵`），`'花费' in text` 恒为假，
# 等于这条闸门从来没生效。现在改成**只框「花费」两个字**、并要求置信度：
#
#   框 (700,900,860,975)        OCR                 置信度   判商会
#   商会（142305_213）          '花费'              0.985    是
#   摆摊+留屏（142305_842）     'ot'                0.346    否
#   摆摊+留屏（143305_986）     'ot'                0.346    否
#   干净摆摊（161822_094）      'OL'                0.604    否
#
# 10ms 左右，且只在读价已经失败的轮次跑。
BOURSE_COST_BOX = (700, 900, 860, 975)
BOURSE_COST: Dict[str, Any] = box_to_ratio(BOURSE_COST_BOX)


def bourse_cost_region() -> Dict[str, Any]:
    """「商会」底栏「花费」的反锚点区域（客户区比例副本）。"""
    return dict(BOURSE_COST)


# ★★ 人机验证窗口的标题「动态验证」（2026-11-14 新增，替代 2 秒整窗扫描）
#
# 背景：没框验证标题时，检测人机验证只能靠 `scan_text()` 整幅扫一遍（约 0.85~2 秒，
# 同步跑在主线程上），每扫一次刷新就卡一下——遮挡发生时读价连续失败，正好把
# 这个扫描触发得最频繁（日志实测：失败第 3 轮起每 5 秒卡 1.2 秒左右）。
#
# 而验证窗口是**位置固定**的居中面板，标题「动态验证」也就在固定位置：
# 拿 `logs\verify` 里全部 5 张真实验证截图（2026-11-12 01:13、2026-11-13 00:31 /
# 02:18 / 18:56、2026-11-14 00:31，均 1932×1145）逐框裁剪核对，标题**全部完整**
# 落在本框内（其中一张整体右移约 30px，仍在框内），单帧识别约 10ms。
VERIFY_TITLE_BOX = (800, 285, 1150, 380)
VERIFY_TITLE: Dict[str, Any] = box_to_ratio(VERIFY_TITLE_BOX)


def verify_title_region() -> Dict[str, Any]:
    """内置的「动态验证」标题框（客户区比例）。用户自己框过就别用这个。"""
    return dict(VERIFY_TITLE)


# ★★ 活动横幅（屏幕底部那种推送卡）右上角的圆形 X（2026-11-14 新增）
#
# 用户 2026-11-14 口径（原话）：「这种情况你得手动帮我点掉这个X」。他给的那张
# 1920×1136 客户区截图里，「天命之弈 12:00开启」横幅从底部中线伸上来，**同时
# 盖住两样东西**：
#   * 摆摊界面底部的「关注」按钮（横幅卡片右沿 ≈ x 1213，关注按钮正好在它下面）；
#   * 购买确认界面的「取消 / 购买」两个按钮（花钱前最后一步被压住）。
#
# 实测（同一张图，逐像素量）：
#   X 圆心 (1222, 826)，直径 41px（crop 1196~1248 × 800~852 时四周还留 5~6px 余量）；
#   横幅卡片本体 ≈ x 667~1213、y 819~1075。
# 底部「N/M + 关注 + 购买」那条在场锚点（`STALL_ALIVE_BOTTOM_BOX`，y 886~978）
# 正好落在横幅里——所以那张图里它读不出字，只能靠顶部页签判在场。
#
# 本框做成**以 X 圆心为几何中心的对称带**（175×79）：`banner_guard` 先按正中心
# 判一次，判不到才在这条带里小范围左右找（横幅换活动、宽度不同时 X 会左右移）。
# 带子左右各留 87px，够覆盖 ±48px 的搜索位移再加半个窗口。
BANNER_CLOSE_SEARCH_BOX = (1135, 787, 1310, 866)
BANNER_CLOSE_SEARCH: Dict[str, Any] = box_to_ratio(BANNER_CLOSE_SEARCH_BOX)


def banner_close_search_region() -> Dict[str, Any]:
    """活动横幅 X 按钮的搜索带（客户区比例，中心 = X 圆心）。"""
    return dict(BANNER_CLOSE_SEARCH)


def is_fixed_region(region: Optional[Dict[str, Any]]) -> bool:
    return str((region or {}).get("src") or "") == "fixed"


def shift_region(region: Dict[str, Any], dx: int = 0, dy: int = 0) -> Dict[str, Any]:
    """把一个「客户区比例」区域整体平移 (dx, dy) 个 1920×1136 基准像素，返回副本。

    为什么需要（2026-12-03 用户报的 bug）：上架弹窗**不是只有一种版面**。内置那
    四个框是按珍品（无量经·精华 / 七宝玲珑灯·精华）量的，普通道具（玫瑰花、神兜兜
    这类日用品）的弹窗行距更紧：用用户的截图逐框实测，同一行「道具名」比内置框
    高约 35px、「单价」那行也高十几像素——内置框只切到数字的上半截，`check_read`
    拿不到数，状态行就一直「读不到单价」，一档都录不进去；名字框则串到了下面那行
    「功能：赠送小伙伴」，条目被建成「玫瑰花赠送小伙伴」。

    窗口大小、DPI 或者游戏改版造成的整体偏移（几像素到几十像素）也是同一个症状。
    与其再量一套死坐标（下次换个道具又对不上），录价端改成发现读不出来就按
    ±12px 上下扫一圈、自己找到那两行在哪（见 `item_price_panel._calibrate_rows`）。

    传进来的区域不会被改；mode 不是 win（老的手动框选格式）原样返回。
    """
    out = dict(region or {})
    if str(out.get("mode") or "") != "win":
        return out
    try:
        out["ry"] = float(out["ry"]) + float(dy) / float(CLIENT_BASE_H)
        out["rx"] = float(out["rx"]) + float(dx) / float(CLIENT_BASE_W)
    except (KeyError, TypeError, ValueError):
        return dict(region or {})
    return out


def scene_view(client: Rect) -> Optional[Rect]:
    """客户区 → 游戏**画面区** (x0, y0, x1, y1)（屏幕物理像素）。

    侧边聊天面板会把客户区横向撑宽，但画面区始终 16:9、锚定左上，
    顶部标签栏恒占高度 4.93%（见 `TAB_BAR_RATIO` 上面的实测表）。
    客户区比 16:9 还窄时（窗口被拖得很瘦）就把宽度截到客户区，此时退回
    「整窗宽度 = 画面宽度」的老行为，不会点出窗口外。
    """
    try:
        cx0, cy0, cx1, cy1 = (int(v) for v in client)
    except (TypeError, ValueError):
        return None
    cw, ch = cx1 - cx0, cy1 - cy0
    if cw < 16 or ch < 16:
        return None
    tab = int(round(ch * TAB_BAR_RATIO))
    sh = ch - tab
    if sh < 16:                       # 异常小的窗口：别硬减出负高度
        sh, tab = ch, 0
    sw = int(round(sh * SCENE_ASPECT))
    if sw > cw:                       # 比 16:9 更窄：按客户区宽度封顶
        sw = cw
    elif cw - sw <= cw * SCENE_DOCK_EPS:
        sw = cw                       # 差得太少，当没有面板（见 SCENE_DOCK_EPS）
    return (cx0, cy0 + tab, cx0 + sw, cy1)


def scene_width(client: Rect) -> int:
    """画面区宽度（像素）；客户区不可用时返回 0。"""
    view = scene_view(client)
    return 0 if not view else int(view[2] - view[0])


def from_ratio_scene(region: Dict[str, Any], client: Rect) -> Optional[Rect]:
    """scene-aware 区域还原（摆符 4:3 支持，2026-12-21）。

    `region` 必须是 `box_to_ratio(..., alt43=...)` 生成的（带 `scene169` + `alt43`）：
      * 当前窗口是 16:9 → 用 `scene169`（1920×1080 画面区基准，自动适配带/不带
        多开标签栏、侧边聊天面板、窗口缩放）；
      * 当前窗口是 4:3 → 用 `alt43`（1536×1152 独立标定，界面不是 16:9 等比缩放）；
      * 9:16 / 认不出比例的窗口 → 返回 None，调用方必须放弃抓图/点击。
    """
    scene = scene_geom.detect_scene(client)
    if scene is None or not scene_geom.supports_lister(scene):
        return None
    src = region.get("alt43") if scene.mode == "4:3" else region.get("scene169")
    if not src:
        return None
    try:
        rx = float(src["rx"])
        ry = float(src["ry"])
        rw = float(src["rw"])
        rh = float(src["rh"])
    except (KeyError, TypeError, ValueError):
        return None
    if not (-1.0 <= rx <= 2.0 and -1.0 <= ry <= 2.0):
        return None
    sx0, sy0, sx1, sy1 = scene.rect
    sw = float(sx1 - sx0)
    sh = float(sy1 - sy0)
    if sw < 8 or sh < 8 or rw <= 0 or rh <= 0:
        return None
    x0 = int(round(sx0 + rx * sw))
    y0 = int(round(sy0 + ry * sh))
    x1 = int(round(sx0 + (rx + rw) * sw))
    y1 = int(round(sy0 + (ry + rh) * sh))
    return (x0, y0, max(x0 + 8, x1), max(y0 + 8, y1))


def from_ratio(region: Dict[str, Any], client: Rect) -> Optional[Rect]:
    """画面区比例 → 屏幕**物理像素**矩形。client 来自 GetClientRect/ClientToScreen。

    x 按「画面区宽度」还原（2026-12-05 起）；y 仍按整窗高度还原——
    后者与「减标签栏、再按 1080 缩放」在代数上完全恒等，改它没有收益，
    只会平白多一份回归风险。

    2026-12-21：带 `alt43` 的 scene-aware 区域（摆符盘面 / 摊位计数两框）改走
    `from_ratio_scene()`，按当前窗口 16:9 / 4:3 用各自标定还原；其余老区域
    口径一个字节都不变。
    """
    if "alt43" in region or "scene169" in region:
        return from_ratio_scene(region, client)
    try:
        rx = float(region["rx"])
        ry = float(region["ry"])
        rw = float(region["rw"])
        rh = float(region["rh"])
    except (KeyError, TypeError, ValueError):
        return None
    if not (-1.0 <= rx <= 2.0 and -1.0 <= ry <= 2.0):
        return None                      # 明显坏数据别拿去截屏
    cx0, cy0, cx1, cy1 = client
    cw = float(cx1 - cx0)
    ch = float(cy1 - cy0)
    if cw < 16 or ch < 16 or rw <= 0 or rh <= 0:
        return None
    view = scene_view(client)
    if view is None:
        return None
    vx0, _vy0, vx1, _vy1 = view
    vw = float(vx1 - vx0)
    if vw < 8:
        return None
    x0 = int(round(vx0 + rx * vw))
    y0 = int(round(cy0 + ry * ch))
    x1 = int(round(vx0 + (rx + rw) * vw))
    y1 = int(round(cy0 + (ry + rh) * ch))
    return (x0, y0, max(x0 + 8, x1), max(y0 + 8, y1))


def bbox_of(box: Sequence) -> Rect:
    """检测框（4×2 或 N×2 顶点）→ 外接矩形 (x0, y0, x1, y1) 整数。"""
    a = np.asarray(box, dtype=float).reshape(-1, 2)
    return (
        int(np.floor(a[:, 0].min())),
        int(np.floor(a[:, 1].min())),
        int(np.ceil(a[:, 0].max())),
        int(np.ceil(a[:, 1].max())),
    )


def scan_text(
    img_bgr: np.ndarray,
    engine,
    predicate: Callable[[str], bool],
    *,
    det_side: int = DET_SIDE,
) -> Optional[str]:
    """整幅扫一遍，返回第一条满足 predicate 的文本（用于兜底找「动态验证」）。

    只在读价连续失败、怀疑弹了验证时才调（一次约 0.85 秒）。
    技巧：**逐框单独识别**，避免 det 把整行串读——这也是当初「框 8 格读错」
    的教训。
    """
    if img_bgr is None or getattr(img_bgr, "size", 0) == 0:
        return None
    try:
        boxes = engine._detect_at(img_bgr, det_side)
    except Exception:                                  # noqa: BLE001
        return None
    h, w = img_bgr.shape[:2]
    for box in boxes:
        x0, y0, x1, y1 = bbox_of(box)
        x0, y0 = max(0, x0 - 3), max(0, y0 - 3)
        x1, y1 = min(w, x1 + 3), min(h, y1 + 3)
        if x1 - x0 < 6 or y1 - y0 < 6:
            continue
        try:
            text, _score, _c = engine.recognize_line(img_bgr[y0:y1, x0:x1])
        except Exception:                              # noqa: BLE001
            continue
        if text and predicate(text):
            return text
    return None
