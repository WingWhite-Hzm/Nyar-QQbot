import botpy
from botpy.message import C2CMessage, GroupMessage
import response
import json


class Client(botpy.Client):
    def __init__(self):
        botpy.Client.__init__(self, intents=botpy.Intents.all())
        self.logger = botpy.logging.get_logger("Nyaruko")
        self.rp = response.Response(self.logger)

    async def on_ready(self):
        self.logger.info("启动成功")

    async def on_c2c_message_create(self, message=C2CMessage):
        reply: list[response.Reply] = self.rp.handleMessage(message, 'C2C')
        await self.send_messages(reply)

    async def on_group_at_message_create(self, message=GroupMessage):
        reply: list[response.Reply] = self.rp.handleMessage(message, 'group')
        await self.send_messages(reply)

    async def send_messages(self, replies: list[response.Reply]):
        # print([reply.msg_seq for reply in replies])
        for reply in replies:
            if reply.target_type == 'C2C':
                if reply.msg_type == 0:
                    await self.api.post_c2c_message(openid=reply.openid,
                                                    content=reply.content,
                                                    msg_id=reply.msg_id,
                                                    msg_seq=reply.msg_seq
                                                    )
                elif reply.msg_type == 7:
                    await self.api.post_c2c_message(openid=reply.openid,
                                                    msg_type=7,
                                                    content=reply.content,
                                                    msg_id=reply.msg_id,
                                                    media=await self.api.post_c2c_file(
                                                        openid=reply.openid, file_type=1, url=reply.attachment[0]),
                                                    msg_seq=reply.msg_seq
                                                    )
            elif reply.target_type == 'group':
                if reply.msg_type == 0:
                    await self.api.post_group_message(group_openid=reply.openid,
                                                      content=reply.content,
                                                      msg_id=reply.msg_id,
                                                      msg_seq=reply.msg_seq
                                                      )
                elif reply.msg_type == 7:
                    await self.api.post_group_message(group_openid=reply.openid,
                                                      msg_type=7,
                                                      content=reply.content,
                                                      msg_id=reply.msg_id,
                                                      media=await self.api.post_group_file(
                                                          group_openid=reply.openid, file_type=1, url=reply.attachment[0]),
                                                      msg_seq=reply.msg_seq
                                                      )

if __name__ == '__main__':
    try:
        with open('./account.json', 'r', encoding='utf-8') as f:
            nyar_account = json.load(f)

        appid = nyar_account['appid']
        secret = nyar_account['secret']

    except FileNotFoundError:
        print("错误：未找到 account.json，请先创建配置文件。")
        exit(1)
    except KeyError as e:
        print(f"错误：account.json 中缺少字段：{e}")
        exit(1)
    except json.JSONDecodeError:
        print("错误：account.json 格式不正确。")
        exit(1)

    nyar = Client()
    nyar.run(appid=appid, secret=secret)