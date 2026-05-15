import os
import re
from typing import Dict, List, Optional, Set
import json

# 常量定义
NUMBERS: Set[str] = set('0123456789')

# 关联技能组：定义技能的标准名称和所有别名
SKILL_GROUPS: Dict[str, Set[str]] = {
	"力量": {"str"},
	"敏捷": {"dex"},
	"意志": {"pow"},
	"体质": {"con"},
	"外貌": {"app"},
	"教育": {"edu"},
	"体型": {"siz"},
	"智力": {"灵感", "int"},
	"理智": {"san", "san值", "理智值"},
	"幸运": {"运气"},
	"魔法": {"mp"},
	"体力": {"hp"},
	"信用评级": {"信用", "信誉"},
	"克苏鲁神话": {"克苏鲁", "cm"},
	"计算机使用": {"计算机", "电脑"},
	"驾驶": {"汽车", "汽车驾驶"},
	"图书馆使用": {"图书馆"},
	"开锁": {"撬锁", "锁匠"},
	"操作重型机械": {"重型操作", "重型机械", "重型"}
}

# 创建别名到标准名称的映射
ALIAS_TO_STANDARD: Dict[str, str] = {}
for standard, aliases in SKILL_GROUPS.items():
	ALIAS_TO_STANDARD[standard] = standard
	for alias in aliases:
		ALIAS_TO_STANDARD[alias] = standard

# 主属性（这些属性在成长时不标记成功）
MAIN_ATTRIBUTES: Set[str] = {
	"力量", "str", "敏捷", "dex", "意志", "pow", "体质", "con", "外貌", "app",
	"教育", "edu", "体型", "siz", "智力", "灵感", "int", "san", "san值", "理智",
	"理智值", "幸运", "运气", "mp", "魔法", "hp", "体力", "克苏鲁", "克苏鲁神话",
	"cm", "信用", "信誉", "信用评级"
}


class Skill:
	def __init__(self, name: str, value: int = 0, can_grow: bool = True, succeeded: bool = False):
		"""
		技能类，封装技能的核心属性

		参数:
		name: 技能的标准名称
		value: 技能值（默认0）
		can_grow: 该技能是否可以成长（默认True）
		succeeded: 该技能是否已成功（默认False）
		"""
		self.name = name
		self.value = value
		self.can_grow = can_grow
		self.succeeded = succeeded

		# 主属性不能成长
		if (self.name in MAIN_ATTRIBUTES or self.name in ALIAS_TO_STANDARD and
				ALIAS_TO_STANDARD[self.name] in MAIN_ATTRIBUTES):
			self.can_grow = False

	def __str__(self) -> str:
		"""返回技能的字符串表示"""
		return f"{self.name}:{self.value}{'*' if self.succeeded else ''}"

	def __repr__(self) -> str:
		"""返回技能的正式表示"""
		return f"<Skill {self.name}={self.value}, can_grow={self.can_grow}, succeeded={self.succeeded}>"

	def increment(self, amount: int = 1) -> int:
		"""增加技能值，返回新值"""
		self.value += amount
		return self.value

	def decrement(self, amount: int = 1) -> int:
		"""减少技能值，返回新值（不低于0）"""
		self.value = max(0, self.value - amount)
		return self.value

	def mark_succeed(self):
		"""标记技能为成功（如果可成长）"""
		if self.can_grow:
			self.succeeded = True

	def reset_succeed(self):
		"""重置成功标记"""
		self.succeeded = False

	def get_aliases(self) -> Set[str]:
		"""获取该技能的所有别名"""
		if self.name in SKILL_GROUPS:
			return SKILL_GROUPS[self.name] | {self.name}
		return {self.name}

	def to_dict(self) -> dict:
		"""将技能转换为字典格式"""
		return {
			"name": self.name,
			"value": self.value,
			"can_grow": self.can_grow,
			"succeeded": self.succeeded
		}

	@classmethod
	def from_dict(cls, data: dict) -> "Skill":
		"""从字典创建技能"""
		return cls(
			name=data["name"],
			value=data["value"],
			can_grow=data.get("can_grow", True),
			succeeded=data.get("succeeded", False)
		)


class SkillManager:
	"""管理技能集合的类"""

	def __init__(self):
		self.skills: Dict[str, Skill] = {}

	def add_skill(self, name: str, value: int = 0, can_grow: bool = True, succeeded: bool = False):
		"""添加一个新技能"""
		standard_name = ALIAS_TO_STANDARD.get(name, name)
		if standard_name in self.skills:
			# 更新现有技能值
			self.skills[standard_name].value = max(self.skills[standard_name].value, value)
			if succeeded:
				self.skills[standard_name].succeeded = succeeded
		else:
			self.skills[standard_name] = Skill(standard_name, value, can_grow, succeeded)

	def get_skill(self, name: str) -> Optional[Skill]:
		"""获取技能对象，不存在则返回None"""
		standard_name = ALIAS_TO_STANDARD.get(name, name)
		return self.skills.get(standard_name)

	def get_skill_value(self, name: str) -> int:
		"""获取技能值，不存在返回-1"""
		skill = self.get_skill(name)
		return skill.value if skill else -1

	def change_skill(self, name: str, delta: int) -> Optional[int]:
		"""修改技能值，返回新值或None（如果技能不存在）"""
		skill = self.get_skill(name)
		if skill:
			return skill.increment(delta) if delta > 0 else skill.decrement(-delta)
		return None

	def mark_succeed(self, name: str):
		"""标记一个技能为成功"""
		skill = self.get_skill(name)
		if skill:
			skill.mark_succeed()

	def reset_all_succeed(self):
		"""重置所有技能的成功标记"""
		for skill in self.skills.values():
			skill.reset_succeed()

	def to_dict(self) -> Dict[str, dict]:
		"""将技能集合转换为字典"""
		return {name: skill.to_dict() for name, skill in self.skills.items()}

	def from_dict(self, data: Dict[str, dict]):
		"""从字典加载技能集合"""
		self.skills = {}
		for name, skill_data in data.items():
			self.skills[name] = Skill.from_dict(skill_data)

	def __str__(self) -> str:
		"""返回所有技能的字符串表示"""
		return ",\t".join(str(skill) for skill in self.skills.values())


def parse_skill_info(info: str) -> SkillManager:
	"""
	解析技能字符串，返回SkillManager对象

	输入格式示例： "侦查25*聆听70*"
	"""
	skill_manager = SkillManager()

	# 使用正则表达式匹配技能名和数值
	pattern = r'([^\d*]+)(\d+)(\*)?'
	matches = re.findall(pattern, info)

	for name, value_str, star in matches:
		# 去除可能的空格
		name = name.strip()
		value = int(value_str)
		succeeded = bool(star)

		# 添加到技能管理器
		skill_manager.add_skill(name, value, succeeded=succeeded)

	return skill_manager


class PC:
	def __init__(self, info: Optional[str] = None):
		self.name: str = ""
		self.skills = SkillManager()  # 使用SkillManager管理技能

		if info is not None:
			parts = info.strip('\n').split(';')
			if len(parts) >= 2:
				self.name = parts[0]
				self.skills = parse_skill_info(parts[1])

	def add_skill(self, name: str, value: int = 0, can_grow: bool = True):
		"""添加一个新技能"""
		self.skills.add_skill(name, value, can_grow)

	def get_skill(self, name: str) -> Optional[Skill]:
		"""获取技能对象，不存在则返回None"""
		return self.skills.get_skill(name)

	def get_skill_value(self, name: str) -> int:
		"""获取技能值，不存在返回-1"""
		return self.skills.get_skill_value(name)

	def get_all_skills(self) -> str:
		"""获取所有技能的字符串表示"""
		info = f"{self.name}：\n"
		info += str(self.skills)
		return info

	def change_skill(self, name: str, delta: int) -> Optional[int]:
		"""
		修改技能值（增加或减少）

		返回修改后的技能值，如果技能不存在则返回None
		"""
		return self.skills.change_skill(name, delta)

	def mark_succeed(self, name: str):
		"""标记一个技能为成功（用于成长）"""
		self.skills.mark_succeed(name)

	def reset_all_succeed(self):
		"""重置所有技能的成功标记"""
		self.skills.reset_all_succeed()

	def to_string(self) -> str:
		"""将PC对象转换为字符串表示（用于保存）"""
		skill_str = ""

		# 遍历所有技能
		for skill in self.skills.skills.values():
			# 添加技能值
			skill_str += f"{skill.name}{skill.value}"

			# 添加成功标记
			if skill.succeeded:
				skill_str += "*"

		return f"{self.name};{skill_str};"

	def to_dict(self) -> dict:
		"""将PC对象转换为字典"""
		return {
			"name": self.name,
			"skills": self.skills.to_dict()
		}

	def export_to_str(self) -> str:
		data: str = self.name + "-"
		# 遍历所有技能
		for skill in self.skills.skills.values():
			# 添加技能值
			data += f"{skill.name}{skill.value}"

			# 添加成功标记
			if skill.succeeded:
				data += "*"
		return data

	@classmethod
	def from_dict(cls, data: dict) -> "PC":
		"""从字典创建PC对象"""
		pc = cls()
		pc.name = data["name"]
		pc.skills.from_dict(data["skills"])
		return pc


class PCManager:
	def __init__(self, save_path: str = "data\\pc.txt", use_json: bool = False):
		self.save_path = save_path
		self.use_json = use_json  # 是否使用JSON格式保存
		self.pcs: List[PC] = []

		os.makedirs(os.path.dirname(self.save_path), exist_ok=True)

		if os.path.exists(self.save_path):
			self.load()
		else:
			self.save()  # 创建空文件

	def save(self):
		"""保存所有PC到文件"""
		if self.use_json:
			self._save_json()
		else:
			self._save_text()

	def _save_text(self):
		"""以文本格式保存"""
		try:
			with open(self.save_path, 'w', encoding='utf-8') as f:
					for pc in self.pcs:
						f.write(pc.to_string() + "\n")
		except Exception as e:
			print(f"保存PC数据时出错：{e}")

	def _save_json(self):
		"""以JSON格式保存"""
		data = [pc.to_dict() for pc in self.pcs]
		with open(self.save_path, 'w', encoding='utf-8') as f:
			json.dump(data, f, ensure_ascii=False, indent=2)

	def load(self):
		"""从文件加载PC"""
		if self.use_json:
			self._load_json()
		else:
			self._load_text()

	def _load_text(self):
		"""从文本格式加载"""
		try:
			with open(self.save_path, 'r', encoding='utf-8') as f:
				for line in f:
					line = line.strip()
					if line:
						try:
							self.pcs.append(PC(line))
						except Exception as e:
							print(f"加载PC数据行时出现错误：{e}，行内容：{line}")
		except FileNotFoundError:
			self.save()
		except Exception as e:
			print(f"加载PC数据时出错: {e}")
			self.pcs = []

	def _load_json(self):
		"""从JSON格式加载"""
		try:
			import json
			with open(self.save_path, 'r', encoding='utf-8') as f:
				data = json.load(f)
				self.pcs = [PC.from_dict(item) for item in data]
		except FileNotFoundError:
			self.save()
		except Exception as e:
			print(f"加载PC数据时出错: {e}")
			self.pcs = []

	def create_pc(self, name: str, skills: str):
		"""创建新PC并保存"""
		pc = PC(f"{name};{skills}")
		self.pcs.append(pc)
		self.save()
		return pc

	def get_pc(self, name: str) -> Optional[PC]:
		"""根据名称获取PC，不存在则返回None"""
		for pc in self.pcs:
			if pc.name == name:
				return pc
		return None

	def get_all_pcs(self) -> List[PC]:
		"""获取所有PC对象"""
		return self.pcs

	def remove_pc(self, name: Optional[str] = None):
		"""
		移除PC：如果name为None，则移除所有；否则移除指定名称的PC
		"""
		if name is None:
			self.pcs.clear()
		else:
			self.pcs = [pc for pc in self.pcs if pc.name != name]
		self.save()

	def update_or_add_pc(self, name: str, skills: str):
		"""
		更新或添加PC：如果已存在同名PC，则更新其技能；否则创建新PC
		"""
		existing_pc = self.get_pc(name)
		if existing_pc:
			# 更新现有PC
			new_skills = parse_skill_info(skills)
			existing_pc.skills = new_skills
		else:
			# 创建新PC
			self.create_pc(name, skills)
		self.save()

	def export_to_json(self, file_path: str):
		"""导出所有PC到JSON文件"""
		import json
		data = [pc.to_dict() for pc in self.pcs]
		with open(file_path, 'w', encoding='utf-8') as f:
			json.dump(data, f, ensure_ascii=False, indent=2)

	def import_from_json(self, file_path: str):
		"""从JSON文件导入PC"""
		import json
		with open(file_path, 'r', encoding='utf-8') as f:
			data = json.load(f)
			self.pcs = [PC.from_dict(item) for item in data]
		self.save()

	def export_to_str(self, name: str = "@all") -> str:
		data: str = ""
		for pc in self.pcs:
			if name == "@all" or pc.name == name:
				data += pc.export_to_str() + '\n'
		return data


# 使用示例
# if __name__ == "__main__":
#     # 创建PC管理器
#     manager = PCManager(use_json=True)
#
#     # 创建示例PC
#     pc_data = "力量40str40敏捷70dex70意志80pow80体质50con50外貌70app70教育60edu60体型45siz45"
#     manager.create_pc("调查员1", pc_data)
#
#     # 获取PC
#     pc = manager.get_pc("调查员1")
#     print("=== 初始技能 ===")
#     print(pc.get_all_skills())
#
#     # 修改技能
#     print("\n=== 修改力量技能 (+5) ===")
#     pc.change_skill("力量", 5)
#     print(f"力量值: {pc.get_skill_value('力量')}")
#     print(f"str值: {pc.get_skill_value('str')}")
#
#     # 标记技能为成功
#     print("\n=== 标记侦查技能为成功 ===")
#     pc.add_skill("侦查", 60)
#     pc.mark_succeed("侦查")
#     print(pc.get_skill("侦查"))
#
#     # 尝试标记主属性为成功
#     print("\n=== 尝试标记力量为成功 (应该失败) ===")
#     pc.mark_succeed("力量")
#     print(pc.get_skill("力量"))
#
#     # 导出为JSON
#     print("\n=== 导出PC数据 ===")
#     manager.export_to_json("pc_backup.json")
#
#     # 重置所有成功标记
#     print("\n=== 重置所有成功标记 ===")
#     pc.reset_all_succeed()
#     print(pc.get_all_skills())
