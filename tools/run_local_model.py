"""独立启动现有 llama-server；不读取 QQ 配置，不启动机器人。"""
import argparse
import subprocess
from pathlib import Path


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--server", type=Path, required=True, help="完整 llama.cpp 运行目录中的可执行文件")
    parser.add_argument("--model", type=Path, required=True, help="GGUF 模型文件")
    parser.add_argument("server_args", nargs=argparse.REMAINDER, help="在 -- 后传递 llama-server 参数")
    args = parser.parse_args(argv)
    server, model = args.server.expanduser().resolve(), args.model.expanduser().resolve()
    if not server.is_file() or not model.is_file():
        parser.error("server 和 model 必须是已存在的文件")
    extra = args.server_args
    if extra[:1] == ["--"]:
        extra = extra[1:]
    try:
        # 参数作为数组传入，含空格路径不会变成 shell 指令；DLL 从完整运行目录加载。
        return subprocess.run([str(server), "-m", str(model), *extra], cwd=server.parent).returncode
    except KeyboardInterrupt:
        return 130
    except OSError:
        parser.exit(1, "模型进程启动失败，请检查可执行文件及运行库。\n")


if __name__ == "__main__":
    raise SystemExit(main())
