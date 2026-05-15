import os
import random
import json
import requests


class Pic:
    def __init__(self):
        self.urls = []
        if os.path.exists("./url.txt"):
            self.load()
        else:
            pass

    def input(self, url):
        response = requests.get("https://pic.vm.mba/upload_by_url.php?url=" + url, timeout=10)
        data = json.loads(response.content)
        if data['data']['url'] not in self.urls:
            self.urls.append(data['data']['url'] + '\n')
            self.save()
        return 1

    def output(self):
        if not self.urls:
            return None
        return random.choice(self.urls).strip()

    def check(self):
        return len(self.urls)

    def save(self):
        data = open("./url.txt", 'w')
        data.writelines(self.urls)
        data.close()

    def load(self):
        data = open("./url.txt", 'r')
        self.urls = data.readlines()
        data.close()
