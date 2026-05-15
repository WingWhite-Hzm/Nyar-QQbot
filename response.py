import os
import userManager
import pcManager
import dice
import pic

success_text = {1: "成功", 2: "困难成功", 3: "极难成功", 4: "大成功", -1: "失败", -2: "大失败"}
success_reply_text = {1: "成功了欸", 2: "是困难成功啊", 3: "居然极难成功", 4: "哇，居然是大成功！", -1: "失败了呢",
                      -2: "嘶~大失败......"}


class Reply:
    """
    A container for messages to be sent
    Reply:
        msg_type: int -> 0:text_only, 7:text_with_image
        content: str -> text
        attachment: list[str] -> [url]
        openid: str -> openid
        target_type: str -> 'C2C' or 'group'
        msg_id: str -> msg_id
        msg_seq: int -> 1~5
        initiate: bool -> use_initiate_sending
    """

    def __init__(self):
        self.msg_type: int = 0
        self.content: str = ""
        self.attachment: list[str] = []
        self.openid: str = ""
        self.target_type: str = "C2C"
        self.msg_id: str = ""
        self.msg_seq: int = 1
        self.initiate: bool = False

    def set_msg_type(self, msg_type: int):
        self.msg_type = msg_type

    def set_content(self, text: str):
        self.content = text

    def set_file(self, url: str):
        self.attachment = [url]
        self.msg_type = 7

    def set_openid(self, openid: str):
        self.openid = openid

    def set_target_type(self, target_type: str):
        self.target_type = target_type

    def set_msg_id(self, msg_id: str):
        self.msg_id = msg_id

    def set_msg_seq(self, msg_seq: int):
        self.msg_seq = msg_seq

    def set_initiate(self, initiate: bool = False):
        self.initiate = initiate

    def add_content(self, text: str):
        self.content += text

    def add_file(self, url: str):
        self.attachment.append(url)
        self.msg_type = 7


class Response:
    def __init__(self, logger):
        self.logger = logger
        self.user = userManager.UserManager()
        self.picture = pic.Pic()

    def get_pc_manager(self, openid: str, source: str) -> pcManager.PCManager:
        """根据聊天环境获取对应的PC管理器"""
        if source == "C2C":
            # 私聊：使用用户openid作为目录
            save_path = f"data/private/{openid}/pc.txt"
        else:  # group
            # 群聊：使用群openid作为目录
            save_path = f"data/group/{openid}/pc.txt"

        # 确保目录存在
        os.makedirs(os.path.dirname(save_path), exist_ok=True)
        return pcManager.PCManager(save_path)

    def handleMessage(self, message, source: str = "C2C") -> list[Reply]:
        is_admin: bool = False
        reply: list[Reply] = [Reply()]
        words: list[str] = self.splitContent(message.content)
        
        # 获取当前环境的openid
        current_openid: str = ""
        if source == "C2C":
            current_openid = message.author.user_openid
            reply[0].set_openid(message.author.user_openid)
            is_admin = self.user.is_master(message.author.user_openid)
        elif source == 'group':
            current_openid = message.group_openid
            reply[0].set_openid(message.group_openid)
            
        reply[0].set_target_type(source)
        reply[0].set_msg_id(message.id)
        reply[0].set_msg_type(0)
        
        # 获取当前环境的PC管理器
        current_pc_manager = self.get_pc_manager(current_openid, source)

        self.updateUserInfo(reply[0].openid, message.id, source)
        self.logger.info(f'''奈亚子读到来自"{reply[0].openid}"的消息"{message.content}"''')
        if message.attachments:
            self.logger.info('还有图片欸' + ''.join(f'"{url}"' for url in message.attachments))

        if not words or not words[0] or words[0][0] != '/':
            reply[0].set_content("为什么不试试/help呢(・ω・)")
            return reply

        command_handles = {
            '/help': lambda: self.help(words, reply[0]),
            '/coc7': lambda: self.coc7(reply[0]),
            '/st': lambda: self.st(words, reply[0], current_pc_manager),
            '/ra': lambda: self.ra(words, reply[0]),
            '/rd': lambda: self.rd(words, reply[0], current_pc_manager),
            '/sc': lambda: self.sc(words, reply[0], current_pc_manager),
            '/rc': lambda: self.rc(words, reply[0]),
            '/rh': lambda: self.rh(message.author.member_openid if source == 'group' else reply[0].openid,
                                   words, reply, source),
            '/add': lambda: self.add(words, reply[0], current_pc_manager),
            '/grow': lambda: self.grow(words, reply[0], current_pc_manager),
            '/check': lambda: self.check(words, reply[0], current_pc_manager),
            '/clear': lambda: self.clear(words, reply[0], current_pc_manager),
            '/pic': lambda: self.pic(words, reply[0]),
            '/send': lambda: is_admin and self.send(words, reply)
        }
        self.logger.info(f"接到施放{words[0]}的请求")
        if words[0] not in command_handles.keys():
            self.logger.info(f"{words[0]}不存在")

        try:
            command_handles.get(
                words[0],
                lambda: reply[0].set_content("这个法术还没学过哦(xwx)")
            )()
        except Exception as e:
            self.logger.error(f"处理指令 {words[0]} 时发生错误：{e}")
            reply[0].set_msg_type(0)
            reply[0].set_content("法术施放失败了，可能是格式不对捏(>_<)")

        return reply

    def splitContent(self, content: str) -> list[str]:
        content = content.replace('\n', ' ')
        words = [word for word in content.split(' ') if word]
        if words and words[0] and words[0][0] == '.':
            words[0] = '/' + words[0][1:]
        return words

    def updateUserInfo(self, openid: str, msg_id: str, user_type: str, msg_seq: int = 2):
        self.user.update(openid, user_type, msg_id, msg_seq=msg_seq)

    def help(self, words: list[str], reply: Reply):
        reply.set_msg_type(0)
        if len(words) == 1:
            reply.set_content('''括号内为选填内容
/help (指令) - 法术分析
/st 名字-技能1数值1技能2数值2 - 调查员创建术
/ra (1d100) - 骰娘之意
/rd 名字 技能 (±变动值*重投次数) - 骰娘之审判
/sc 名字 (±变动值*重投次数) 理智减值 - 直面混沌
/rc (变动值1) (变动值2) - 混沌对抗
/rh (1d6) - 帷幕之骰
/add 名字 技能 改变值 - 自然的馈赠
/grow 名字 成长加值 - 成长
/check (名字) (技能) - 全视之眼
/clear (名字) - 凐灭
/pic - 看看我的''')
        elif words[1] in ("/help", "help"):
            reply.set_content('''括号内为选填内容
/help (指令) - 法术分析
/st 名字-技能1数值1技能2数值2 - 调查员创建术
/ra (1d100) - 骰娘之意
/rd 名字 技能 (±变动值*重投次数) - 骰娘之审判
/sc 名字 (±变动值*重投次数) 理智减值 - 直面混沌
/rc (变动值1) (变动值2) - 混沌对抗
/rh (1d6) - 帷幕之骰
/add 名字 技能 改变值 - 自然的馈赠
/grow 名字 成长加值 - 成长
/check (名字) (技能) - 全视之眼
/clear (名字) - 凐灭
/pic - 看看我的
所以你问这个是认真的？''')
        elif words[1] in ("/st", "st"):
            reply.set_content('''/st 调查员创建术
格式：/st 名字-技能1数值1技能2数值2
使用本法术将生成一个调查员，但仅保留名字、技能和数值
角色卡的带名字骰娘导入可直接使用''')
        elif words[1] in ("/ra", "ra"):
            reply.set_content('''/ra 骰娘之意
格式：/ra (形如2d6+1*3的一条式子)
本法术会从混沌的未来中抽出一个数值
先计算d运算，+-和*同级''')
        elif words[1] in ("/rd", "rd"):
            reply.set_content('''/rd 骰娘之审判
格式：/rd 名字 技能 (±变动值*重投次数)
本法术会召唤骰娘对角色的行为进行裁定
如果名字咏唱为@all，则对所有人进行裁定''')
        elif words[1] in ("/sc", "sc"):
            reply.set_content('''/sc 直面混沌
格式：/sc 名字 (±变动值*重投次数) 理智减值
本法术会进行san check
如果名字咏唱为@all，则对所有人san check
理智减值格式应为：成功减值/失败减值''')
        elif words[1] in ("/rc", "rc"):
            reply.set_content('''/rc 混沌对抗
格式：/rc (变动值1) (变动值2)
本法术会展现对抗双方的未来''')
        elif words[1] in ("/rh", "rh"):
            reply.set_content('''/rh 帷幕之骰
格式：/rh (形如2d6+1*3的一条式子)
本法术会从混沌的未来中抽出一个数值，但只有施法者可见''')
        elif words[1] in ("/add", "add"):
            reply.set_content('''/add 自然的馈赠
格式：/add 名字 技能 改变值
本法术会给予指定个体一个值的改变
改变值可以是一条式子''')
        elif words[1] in ("/grow", "grow"):
            reply.set_content('''/grow 成长
格式：/grow 名字 成长加值
本法术会为成功的技能赋予成长
上限是80（会被拉回上限）''')
        elif words[1] in ("/check", "check"):
            reply.set_content('''/check 全视之眼
格式：/check (名字) (技能)
本法术会将特定个体量化展现
若不填入任何信息则默认全部''')
        elif words[1] in ("/clear", "clear"):
            reply.set_content('''/clear 凐灭
格式：/clear (名字)
本法术会将上层叙事对特定存在的连接强制解除
若不填入任何信息则默认全部''')
        elif words[1] in ("/pic", "pic"):
            reply.set_content('''/pic 看看我的
有什么用呢？好好奇啊''')
        else:
            reply.set_content('''这个法术还没学过哦(xwx)''')

    def coc7(self, reply: Reply):
        STR = dice.calculate("3D6*5")
        CON = dice.calculate("3D6*5")
        SIZ = dice.calculate("2D6+6*5")
        DEX = dice.calculate("3D6*5")
        APP = dice.calculate("3D6*5")
        INT = dice.calculate("2D6+6*5")
        POW = dice.calculate("3D6*5")
        EDU = dice.calculate("2D6+6*5")
        reply.set_content(f"属性roll好了哦~\n力量：{STR}\t体质：{CON}\t体型：{SIZ}\t敏捷：{DEX}\t外貌：{APP}\t智力：{INT}\t意志：{POW}\t教育：{EDU}")

    def st(self, words: list[str], reply: Reply, pc_manager: pcManager.PCManager):
        if len(words) != 2 or '-' not in words[1]:
            reply.set_content('''/st 调查员创建术
    格式：/st 名字-技能1数值1技能2数值2
    使用本法术将生成一个调查员，但仅保留名字、技能和数值
    角色卡的带名字骰娘导入可直接使用''')
            return

        name, skills = words[1].split('-', 1)

        if not name.strip() or not skills.strip():
            reply.set_content("名字或技能信息不能为空捏(·x·)")
            return

        pc_manager.update_or_add_pc(name.strip(), skills.strip())
        pc = pc_manager.get_pc(name.strip())
        reply.set_content(f"出现了新的调查员「{pc.name}」")
    def ra(self, words: list[str], reply: Reply):
        if len(words) != 2:
            reply.set_content('''/ra 骰娘之意
格式：/ra (形如2d6+1*3的一条式子)
本法术会从混沌的未来中抽出一个数值
先计算d运算，+-和*同级''')
            return
        num = dice.calculate(words[1])
        if num is None:
            reply.set_content("格式好像错了捏(·x·)")
            return
        reply.set_content(f"骰娘认为这是{num}点")

    def rd(self, words: list[str], reply: Reply, pc_manager: pcManager.PCManager):
        if len(words) not in (3, 4):
            reply.set_content('''/rd 骰娘之审判
格式：/rd 名字 技能 (±变动值*重投次数)
本法术会召唤骰娘对角色的行为进行裁定
如果名字咏唱为@all，则对所有人进行裁定''')
            return
        name = words[1]
        skill = words[2]

        modifier = 0
        reroll = 1
        if len(words) >= 4:
            words[3] += '*1'
            modifier, reroll = words[3].split('*')[0:2]
            try:
                modifier = dice.calculate(modifier)
                reroll = int(reroll)
            except ValueError as e:
                self.logger.error(f"rd中附加内容格式错误：{e}")
                reply.set_content("格式好像错了捏(·x·)")
                return
            if modifier is None:
                self.logger.error("rd中附加内容格式错误")
                reply.set_content("格式好像错了捏(·x·)")
                return
            if not dice.is_valid_reroll_times(reroll):
                reply.set_content("重投次数有点怪捏(·x·)")
                return

        pc_exist = False
        skill_exist = False
        for pc in pc_manager.get_all_pcs():
            if name == '@all' or name == pc.name:
                pc_exist = True
                skill_value = pc.get_skill_value(skill)
                if skill_value == -1:
                    continue
                skill_exist = True
                reply.add_content(f"{pc.name}：\n")
                total = skill_value + modifier
                result = dice.decide(total, reroll)
                final_success = -2 if reroll >= 0 else 4
                for roll, success in result:
                    reply.add_content(f"    {roll}/{total}，{success_text[success]}\n")
                    final_success = max(final_success, success) if reroll >= 0 else min(final_success, success)
                reply.add_content(f"  {success_reply_text[final_success]}\n")
                if final_success > 0:
                    pc.mark_succeed(skill)
        if not pc_exist:
            reply.set_content("好像没有这个人捏(>_<)")
        elif not skill_exist:
            reply.set_content("好像没有这个技能捏(>_<)")
        reply.set_content(reply.content.strip())
        pc_manager.save()

    def sc(self, words: list[str], reply: Reply, pc_manager: pcManager.PCManager):
        if len(words) not in (3, 4):
            reply.set_content('''/sc 直面混沌
格式：/sc 名字 (±变动值*重投次数) 理智减值
本法术会进行san check
如果名字咏唱为@all，则对所有人san check
理智减值格式应为：成功减值/失败减值''')
            return

        modifier = 0
        reroll = 1
        if len(words) == 4:
            words[2] += "*1"
            modifier, reroll = words[2].split('*')[0:2]
            try:
                modifier = dice.calculate(modifier)
                reroll = dice.calculate(reroll)
            except ValueError as e:
                self.logger.error(f"sc中附加内容格式错误：{e}")
                reply.set_content("格式好像错了捏(·x·)")
                return
            if modifier is None:
                self.logger.error("sc中附加内容格式错误")
                reply.set_content("格式好像错了捏(·x·)")
                return
            if not dice.is_valid_reroll_times(reroll):
                reply.set_content("重投次数有点怪捏(·x·)")
                return
        try:
            success_loss, failure_loss = words[-1].split('/')[0:2]
        except Exception as e:
            self.logger.error(f"sc中理智减值格式错误：{e}")
            reply.set_content("格式好像错了捏(·x·)")
            return

        if not dice.is_valid_formula(success_loss) or not dice.is_valid_formula(failure_loss):
            self.logger.error("sc中理智减值表达式非法")
            reply.set_content("格式好像错了捏(·x·)")
            return

        name = words[1]

        pc_exist = False
        pow_exist = False
        for pc in pc_manager.get_all_pcs():
            if name == '@all' or name == pc.name:
                pc_exist = True
                if pc.get_skill_value('pow') == -1:
                    continue
                pow_exist = True
                value = pc.get_skill_value('pow')
                result = dice.decide(value + modifier, reroll)

                if result is None:
                    reply.set_content("重投次数有点怪捏(·x·)")
                    return

                success = (reroll < 0)
                for _, s in result:
                    if reroll >= 0 and s > 0:
                        success = True
                        break
                    if reroll < 0 and s < 0:
                        success = False
                        break
                if success:
                    loss = dice.calculate(success_loss)
                else:
                    loss = dice.calculate(failure_loss)
                old_san = pc.get_skill_value('san')
                new_san = pc.change_skill('san', -loss)
                reply.add_content(f"{pc.name}：{'成功' if success else '失败'}，san：{old_san}-{loss}={new_san}\n")
        if not pc_exist:
            reply.set_content("好像没有这个人捏(>_<)")
        elif not pow_exist:
            reply.set_content("好像没有意志捏(>_<)")
        reply.content = reply.content.strip('\n')
        pc_manager.save()

    def rc(self, words: list[str], reply: Reply):
        if len(words) not in (1, 2, 3):
            reply.set_content('''/rc 混沌对抗
格式：/rc (变动值1) (变动值2)
本法术会展现对抗双方的未来''')
            return
        add_1, add_2 = 0, 0
        if len(words) >= 2:
            add_1 = dice.calculate(words[1])
        if len(words) == 3:
            add_2 = dice.calculate(words[2])
        if add_1 is None or add_2 is None:
            reply.set_content("格式好像错了捏(·x·)")
            return
        num_1 = dice.calculate('1d100') + add_1
        num_2 = dice.calculate('1d100') + add_2
        if num_1 >= num_2:
            reply.set_content(f"{num_1}/{num_2}，对抗成功(>ω<)")
        else:
            reply.set_content(f"{num_1}/{num_2}，对抗失败(>_<)")

    def rh(self, openid: str, words: list[str], replies: list[Reply], source: str):
        if len(words) == 1:
            words.append('1d100')
        if len(words) != 2:
            replies[0].set_content('''/rh 帷幕之骰
格式：/rh (形如2d6+1*3的一条式子)
本法术会从混沌的未来中抽出一个数值，但只有施法者可见''')
            return
        if source == 'C2C':
            self.ra(words, replies[0])
            return
        num = dice.calculate(words[1])
        if num is None:
            replies[0].set_content("格式好像错了捏(·x·)")
            return
        replies[0].set_content("骰子已掷出，祝好运ψ(｀∇´)ψ")
        target_user = self.user.search(openid)
        if target_user is None:
            replies[0].set_content("暂时找不到施法者的信息，先私聊我一次再试试捏(>_<)")
            return

        replies[0].set_content("骰子已掷出，祝好运ψ(｀∇´)ψ")

        replies.append(Reply())
        replies[-1].set_target_type("C2C")
        replies[-1].set_openid(openid)
        replies[-1].set_content(f"骰娘认为这是{num}点")
        replies[-1].set_msg_id(target_user.msg_id)
        replies[-1].set_msg_seq(target_user.msg_seq)
        target_user.add_msg_seq()

    def add(self, words: list[str], reply: Reply, pc_manager: pcManager.PCManager):

        if len(words) != 4:
            reply.set_content('''/add 自然的馈赠
格式：/add 名字 技能 改变值
本法术会给予指定个体一个值的改变
改变值可以是一条式子''')
            return

        name = words[1]
        skill = words[2]
        change = words[3]
        pc = pc_manager.get_pc(name)
        if pc is None:
            reply.set_content('好像没有这个人捏(>_<)')
            return
        old_value = pc.get_skill_value(skill)
        if old_value == -1:
            reply.set_content('好像没有这个技能捏(>_<)')
            return
        change = dice.calculate(change)
        if change is None:
            reply.set_content("格式好像错了捏(·x·)")
            return
        new_value = pc.change_skill(skill, change)

        if change > 0:
            reply.set_content(f"{pc.name}：{skill}：{old_value}+{change}={new_value}")
        else:
            reply.set_content(f"{pc.name}：{skill}：{old_value}-{-change}={new_value}")
        pc_manager.save()

    def check(self, words: list[str], reply: Reply, pc_manager: pcManager.PCManager):
        if len(words) not in (1, 2, 3):
            reply.set_content('''/check 全视之眼
格式：/check (名字) (技能)
本法术会将特定个体量化展现
若不填入任何信息则默认全部''')
            return
        name, skill = '@all', '@all'
        if len(words) >= 2:
            name = words[1]
        if len(words) == 3:
            skill = words[2]

        pc_exist = False
        skill_exist = (skill == '@all')
        for pc in pc_manager.get_all_pcs():
            if name == '@all' or name == pc.name:
                pc_exist = True
                if skill == '@all':
                    reply.add_content(pc.get_all_skills() + '\n')
                else:
                    if pc.skills.get_skill(skill) is None:
                        continue
                    skill_exist = True
                    reply.add_content(f"{pc.name}：{skill}：{pc.get_skill(skill)}\n")
        if not pc_exist and name == '@all':
            reply.set_content('好像还没有人捏~')
        elif not pc_exist:
            reply.set_content('好像没有这个人捏(>_<)')
        elif not skill_exist:
            reply.set_content('好像没有这个技能捏(>_<)')
        reply.content = reply.content.strip('\n')

    def grow(self, words: list[str], reply: Reply, pc_manager: pcManager.PCManager):
        if len(words) != 3:
            reply.set_content('''/grow 成长
格式：/grow 名字 成长加值
本法术会为成功的技能赋予成长
上限是80（会被拉回上限）''')
            return

        name = words[1]
        growth_expr = words[2]
        if not dice.is_valid_formula(growth_expr):
            self.logger.error("grow中成长加值格式错误")
            reply.set_content("格式好像错了捏(·x·)")
            return

        pc = pc_manager.get_pc(name)
        if pc is None:
            reply.set_content('好像没有这个人捏(>_<)')
            return

        grown_skills = []
        for skill_name, skill_obj in pc.skills.skills.items():
            if skill_obj.can_grow and skill_obj.succeeded:
                growth_value = dice.calculate(growth_expr)

                old_value = skill_obj.value

                # 计算实际成长值（不超过80上限）
                actual_growth = growth_value
                if old_value + growth_value > 80:
                    actual_growth = 80 - old_value
                elif old_value + growth_value < 0:
                    actual_growth = 0 - old_value

                # 应用成长
                new_value = skill_obj.increment(actual_growth)
                skill_obj.reset_succeed()  # 重置成功标记

                # 记录成长详情
                grown_skills.append((skill_name, old_value, actual_growth, new_value, growth_value))
        # 处理结果
        if not grown_skills:
            reply.set_content(f"{name}没有可成长的技能(>_<)")
            return

        # 构建回复内容
        content = f"{name}：\n"
        for skill, old_val, actual_growth, new_val, full_growth in grown_skills:
            # 判断是否达到上限
            if old_val + full_growth > 80 or old_val + full_growth < 0:
                content += f"    {skill}：{old_val}+{full_growth}->{new_val}\n"
            else:
                content += f"    {skill}：{old_val}+{full_growth}={new_val}\n"

        reply.set_content(content)
        pc_manager.save()

    def clear(self, words: list[str], reply: Reply, pc_manager: pcManager.PCManager):
        if len(words) not in (1, 2):
            reply.set_content('''/clear 凐灭
格式：/clear (名字)
本法术会将上层叙事对特定存在的连接强制解除
若不填入任何信息则默认全部''')
            return
        name = '@all'
        if len(words) == 2:
            name = words[1]
        if name == '@all':
            pc_manager.remove_pc()
            reply.set_content("所有调查员全部归于混沌吧！ψ(｀∇´)ψ")
        else:
            if pc_manager.get_pc(name) is None:
                reply.set_content('好像没有这个人捏(>_<)')
                return
            pc_manager.remove_pc(name)
            reply.set_content(name + "骂骂咧咧地离开了世界")

    def pic(self, words: list[str], reply: Reply):
        if len(words) != 1:
            reply.set_content('''/pic 看看我的\n整点好图(。・ω・。)''')
            return
        url = self.picture.output()
        if url is None:
            reply.set_msg_type(0)
            reply.set_content("现在还没有图可以发捏(>_<)")
            return
        reply.set_msg_type(7)
        reply.set_content("今日份的图")
        reply.add_file(url)

    def send(self, words: list[str], replies: list[Reply]):
        if len(words) < 4:
            replies[0].set_content("格式不对啦~(>_<)")
            return

        replies.append(Reply())
        type_handle = {
            'C2C': lambda: replies[-1].set_target_type('C2C') or self.user.search(words[1]),
            'C2C+': lambda: replies[-1].set_target_type('C2C') or replies[-1].set_initiate(True) or self.user.search(words[1]),
            'group': lambda: replies[-1].set_target_type('group') or self.user.search(words[1]),
            'group+': lambda: replies[-1].set_target_type('group') or replies[-1].set_initiate(True) or self.user.search(words[1])
        }
        target = type_handle.get(words[2], lambda: replies.pop())()
        if replies[-1].openid:
            replies[0].set_content("格式不对啦~(>_<)")
            return
        elif target is None:
            replies[0].set_content("找不到人啦~(>_<)")
            return
        elif words[2][-1] != '+':
            replies[-1].set_msg_seq(target.msg_seq)
            replies[-1].set_msg_id(target.msg_id)
            target.add_msg_seq()

        replies[-1].set_openid(target.openid)
        replies[-1].add_content(' '.join(f'{words[i]}' for i in range(len(words)) if i >= 3))
        replies[0].set_content('消息发出了唷~')

    def re_pic(self, recall):
        recall[1] = 'Ciallo～(∠・ω< )⌒★'
