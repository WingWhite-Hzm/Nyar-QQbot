import os


class User:
	"""
	A container for storing user information
	User:
		nickname: str -> for admin to identify the user
		openid: str -> for server to identify the user
		user_type: str -> 'C2C or 'group'
		msg_id: str -> the msg_id of the user's last message
		msg_seq: int -> 1~5, record the number of responses that have been used
	"""
	def __init__(self, openid: str, user_type: str, msg_id: str, nickname: str = ""):
		self.openid: str = openid
		self.user_type: str = user_type
		self.nickname: str = nickname
		self.msg_id: str = msg_id
		self.msg_seq: int = 2

	def set_nickname(self, nickname: str) -> None:
		self.nickname = nickname

	def set_msg_id(self, msg_id: str) -> None:
		self.msg_id = msg_id

	def set_msg_seq(self, msg_seq: int) -> None:
		self.msg_seq = msg_seq

	def add_msg_seq(self) -> int:
		self.msg_seq += 1
		return self.msg_seq


class UserManager:
	"""
	A class for managing user information
	UserManager:
		self.users: list[User] -> storing users
		self.master: User -> admin's information

		self.save() -> save the current configuration
		self.load() -> load configuration
		self.update(t, openid, msg_id, nickname, msg_seq) -> update configuration
		self.search(keyword): User -> retrieve the user from the database
	"""
	def __init__(self):
		with open("data\\master.txt", "r", encoding="utf-8") as file:
			self.master_openid: str = file.readline().strip()

		self.users: list[User] = []
		if os.path.exists(".\\data\\user.txt") and os.path.exists(".\\data\\user.txt"):
			self.load()
		else:
			self.save()

	def save(self) -> None:
		os.makedirs("./data", exist_ok=True)
		data = [f"{user.nickname};{user.user_type};{user.openid};{user.msg_id};\n" for user in self.users]
		with open(".\\data\\user.txt", "w", encoding="utf-8") as file:
			file.writelines(data)

	def load(self) -> None:
		with open(".\\data\\user.txt", "r", encoding="utf-8") as file:
			data = file.readlines()
			self.users.clear()
			for i in data:
				info = i.split(';')
				self.users.append(User(info[2], info[1], info[3], info[0]))

	def search(self, keyword: str) -> User|None:
		for user in self.users:
			if hasattr(user, 'openid') and user.openid == keyword:
				return user
			elif hasattr(user, 'nickname') and user.nickname == keyword:
				return user
		return None

	def update(self, openid: str, user_type: str, msg_id: str, nickname: str = "", msg_seq: int = 2) -> None:
		user = self.search(openid)
		if user is not None:
			user.set_msg_id(msg_id)
			if nickname:
				user.set_nickname(nickname)
			user.msg_seq = msg_seq
		else:
			self.users.append(User(openid, user_type, msg_id, nickname))
			self.users[-1].set_msg_seq(2)
		self.save()

	def is_master(self, openid: str) -> bool:
		return openid == self.master_openid

