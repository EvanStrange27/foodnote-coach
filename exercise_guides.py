"""教练处方中的动作知识。个人处方可补充新动作或覆盖同名动作的提示。"""

from typing import NamedTuple

from xunji import XunjiError


class ExerciseGuide(NamedTuple):
    primary: tuple[str, ...]
    secondary: tuple[str, ...]
    cue: str
    mistake: str


GUIDES = {
    "杠铃卧推": ExerciseGuide(
        ("胸大肌",), ("肱三头肌", "三角肌前束"),
        "双脚踩稳，肩胛贴凳，杠铃受控落到胸前，再推回肩部上方。",
        "杠铃触胸时容易反弹或让手腕后折。放慢下落，让杠铃压在掌根、前臂承住重量。",
    ),
    "上斜史密斯机卧推": ExerciseGuide(
        ("胸大肌锁骨部（上胸）",), ("三角肌前束", "肱三头肌"),
        "调整凳位与倾角，让杠铃下降到上胸附近时前臂接近竖直，双脚全程踩稳。",
        "凳子太靠前或太靠后会让肘偏离杠下。先用空杆试落点，再固定凳位。",
    ),
    "阿诺德推肩": ExerciseGuide(
        ("三角肌前束", "三角肌中束"), ("肱三头肌", "前锯肌"),
        "坐稳，哑铃起于肩前，随上推自然旋转，控制哑铃沿原路回到肩前。",
        "推到头顶时容易挺腰借力。肋骨和骨盆保持对齐，躯干开始后仰时调轻重量。",
    ),
    "把手式蝴蝶机飞鸟": ExerciseGuide(
        ("胸大肌",), ("三角肌前束",),
        "调座位使把手约在胸部高度，背部贴垫，肘微屈，双臂沿弧线向前合拢。",
        "回程过深容易让肩膀向前翻。缩小打开的幅度，让肩部贴稳靠垫再合拢。",
    ),
    "绳索侧平举（单边）": ExerciseGuide(
        ("三角肌中束",), ("冈上肌", "斜方肌"),
        "侧对低位滑轮，肘微屈，用上臂向侧前方抬起，停稳后缓慢回落。",
        "耸肩或甩动躯干会带起重量。先调轻一档，让肘带动手臂、两肩保持平稳。",
    ),
    "绳索臂屈伸": ExerciseGuide(
        ("肱三头肌",), ("肘肌",),
        "双手握高位绳，上臂贴近躯干，伸直肘关节，再控制绳索回到起点。",
        "为把绳压到底而前后甩肘。先固定上臂，只让前臂绕肘转动，必要时减重。",
    ),
    "引体向上（辅助）": ExerciseGuide(
        ("背阔肌",), ("肱二头肌", "肱肌", "斜方肌下部"),
        "稳住助力垫，从可控的伸臂位置把双肘拉向肋侧，每次达到相同高度，缓缓放下。",
        "末几次容易摆腿、伸下巴或少放一截。稳住躯干，动作幅度缩短就增加一档助力。",
    ),
    "宽距高位下拉": ExerciseGuide(
        ("背阔肌",), ("大圆肌", "肱二头肌", "肱肌"),
        "压稳大腿，握距略宽于肩，躯干轻微后倾，肘向下拉至上胸前，再慢慢伸臂。",
        "上身大幅后仰会把下拉变成划船。固定躯干角度，把杆拉向上胸前方。",
    ),
    "坐姿划船": ExerciseGuide(
        ("菱形肌", "斜方肌中部"), ("背阔肌", "三角肌后束", "肱二头肌"),
        "脚掌踩稳，躯干保持稳定，把肘向后带、把手拉向下胸至上腹，回程让肩胛自然向前。",
        "容易靠后仰和蹬腿把重量甩回来。减轻一档，先让握把和胸廓的距离随手肘移动。",
    ),
    "面拉": ExerciseGuide(
        ("三角肌后束", "斜方肌中部"), ("菱形肌", "冈下肌", "小圆肌"),
        "绳索置于面部附近的高度，双肘自然打开，绳端分向脸的两侧，再控制回程。",
        "重量太大时会后仰或把绳拉向胸口。站稳、减轻负重，使双手能在脸侧短暂停住。",
    ),
    "EZ杆二头弯举": ExerciseGuide(
        ("肱二头肌",), ("肱肌", "肱桡肌"),
        "握住曲杆舒适的斜角，上臂贴近身体，平稳屈肘并控制下放。",
        "甩臀或手肘前移会把杠送上去。把上臂固定在体侧，能控制下放再加重量。",
    ),
    "锤式弯举": ExerciseGuide(
        ("肱肌", "肱桡肌"), ("肱二头肌",),
        "掌心始终相对，肘靠体侧弯起哑铃，再控制放下。两侧分别保持同样幅度。",
        "抬肩或向后摆身容易代偿。稳住手腕和上臂，借力明显时换轻一档。",
    ),
    "哑铃保加利亚蹲": ExerciseGuide(
        ("股四头肌", "臀大肌"), ("臀中肌", "大收肌"),
        "后脚轻搭凳面，前脚全掌踩稳，前膝跟随脚尖方向下蹲，再用前腿站起。",
        "用后脚猛蹬或前膝内扣会让重心偏移。扶稳重调步距，让压力留在前脚。",
    ),
    "杠铃罗马尼亚硬拉": ExerciseGuide(
        ("腘绳肌", "臀大肌"), ("竖脊肌", "大收肌"),
        "膝微屈，臀向后推，杠铃贴腿下降。大腿后侧有张力、背部仍稳定时伸髋站起。",
        "为了降低杠铃而弓腰或不断屈膝。让杠贴腿，腰背开始改变姿势前就结束下放。",
    ),
    "坐姿腿屈伸": ExerciseGuide(
        ("股四头肌",), (),
        "膝对准器械转轴，滚垫放在小腿下端，臀背贴垫，伸膝时控制住重量。",
        "臀部离座、踢起配重后直接砸落。调好座椅，减重到回程也能放稳。",
    ),
    "坐姿腿弯举": ExerciseGuide(
        ("腘绳肌",), ("腓肠肌",),
        "膝对准转轴，大腿压垫固定，脚跟向座椅下方卷回，再缓慢伸膝。",
        "骨盆向前滑或臀部离座会缩短有效行程。贴住靠垫、固定大腿后再屈膝。",
    ),
    "站姿自重提踵": ExerciseGuide(
        ("腓肠肌", "比目鱼肌"), ("足踝稳定肌群",),
        "轻扶固定支撑，双脚前掌均匀受力，缓慢提起脚跟，顶端停一下再落下。",
        "弹跳或脚踝向外翻会让动作变短。保持脚尖朝前，脚跟垂直升降。",
    ),
    "悬挂抬腿": ExerciseGuide(
        ("腹直肌", "髋屈肌群"), ("腹斜肌", "前臂握肌"),
        "稳住悬垂，呼气抬腿并把骨盆轻轻向上卷，慢放到躯干稳定再开始下一次。",
        "摆腿借力或只抬大腿会漏掉卷起骨盆的动作。先屈膝缩短力臂，每次从静止开始。",
    ),
}


def muscle_names(values):
    if not isinstance(values, (list, tuple)):
        return ()
    return tuple(dict.fromkeys(v.strip() for v in values if isinstance(v, str) and v.strip()))


def guide_for(move):
    base = GUIDES.get(move["name"], ExerciseGuide((), (), "", ""))
    cue = move.get("cue")
    mistake = move.get("common_mistake")
    return ExerciseGuide(
        muscle_names(move.get("primary_muscles", base.primary)),
        muscle_names(move.get("secondary_muscles", base.secondary)),
        cue.strip() if isinstance(cue, str) and cue.strip() else base.cue,
        mistake.strip() if isinstance(mistake, str) and mistake.strip() else base.mistake,
    )


def guided_plan(plan):
    """将展示时采用的知识保存在报告里，便于离线阅读和后续沿用。"""
    moves = []
    for move in plan["moves"]:
        guide = guide_for(move)
        if not guide.primary or not guide.cue or not guide.mistake or (
            move["name"] not in GUIDES and "secondary_muscles" not in move
        ):
            raise XunjiError(f"请在{move['name']}的处方中补齐主练肌群、协同肌群、动作要点和易错纠正。")
        moves.append(
            dict(
                move,
                primary_muscles=list(guide.primary),
                secondary_muscles=list(guide.secondary),
                cue=guide.cue,
                common_mistake=guide.mistake,
            )
        )
    return dict(plan, moves=moves)
