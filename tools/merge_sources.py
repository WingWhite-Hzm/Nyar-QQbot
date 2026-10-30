import os


def merge_py_files_dfs(target_dir, output_dir=".", output_prefix="merged_output", max_lines=2000):
    """
    使用 DFS 遍历指定目录，读取所有 .py 文件并合并写入新文件。
    单个输出文件长度尽量不超过 max_lines。

    :param target_dir: 需要遍历的目标目录
    :param output_dir: 合并后文件的保存目录（默认当前目录）
    :param output_prefix: 合并后文件名的前缀
    :param max_lines: 每个合并文件的最大行数限制
    """
    py_files = []

    # 需要忽略的文件或目录
    ignore_items = {
        ".idea", ".git", ".codex-tmp", "__pycache__", ".venv", ".venv313", "output_merged", "signs", "data", "test.py", "merge_file.py",
        "chat", "chat_test.py", "memory_manager.py"
    }

    # 1. 使用 DFS 遍历目录搜集所有 .py 文件路径
    def dfs_traverse(current_dir):
        try:
            items = sorted(os.listdir(current_dir))
        except PermissionError:
            return  # 忽略没有权限访问的目录

        for item in items:
            if item in ignore_items:
                continue

            path = os.path.join(current_dir, item)

            if os.path.isdir(path):
                dfs_traverse(path)
            elif os.path.isfile(path) and path.endswith(".py"):
                py_files.append(path)

    # 新增功能：输出本次合并的文件结构
    def print_file_structure():
        print("\n本次将合并以下 .py 文件：")

        for file_path in py_files:
            # 输出相对于 target_dir 的路径，避免控制台显示过长的绝对路径
            relative_path = os.path.relpath(file_path, target_dir)
            print(relative_path)

        print()

    dfs_traverse(target_dir)

    if not py_files:
        print(f"在目录 '{target_dir}' 中没有找到任何 .py 文件。")
        return

    # 输出文件结构
    print_file_structure()

    # 确保输出目录存在
    os.makedirs(output_dir, exist_ok=True)

    file_index = 1
    current_lines = 0
    out_file = None

    # 辅助函数：打开一个新的输出文件
    def open_new_file():
        nonlocal out_file, file_index, current_lines

        if out_file:
            out_file.close()

        out_filename = os.path.join(output_dir, f"{output_prefix}_{file_index}.py")
        out_file = open(out_filename, "w", encoding="utf-8")

        print(f"正在写入新文件: {out_filename}")

        file_index += 1
        current_lines = 0

        return out_file

    out_file = open_new_file()

    # 2. 读取文件并写入
    for file_path in py_files:
        try:
            with open(file_path, "r", encoding="utf-8") as f:
                lines = f.readlines()
        except UnicodeDecodeError:
            print(f"警告: 无法以 utf-8 读取文件 {file_path}，已跳过。")
            continue
        except Exception as e:
            print(f"警告: 读取文件 {file_path} 时发生错误 ({e})，已跳过。")
            continue

        filename = os.path.basename(file_path)
        header = f"===== {filename} =====\n"

        lines_to_add = len(lines) + 1

        if current_lines + lines_to_add > max_lines and current_lines > 0:
            out_file = open_new_file()

        out_file.write(header)
        out_file.writelines(lines)
        current_lines += lines_to_add

        if lines and not lines[-1].endswith("\n"):
            out_file.write("\n")
            current_lines += 1

    if out_file:
        out_file.close()

    print(f"\n合并完成！共处理了 {len(py_files)} 个 .py 文件，生成了 {file_index - 1} 个合并文件。")


# ================= 使用示例 =================
if __name__ == "__main__":
    TARGET_DIRECTORY = "./nyar_bot"

    merge_py_files_dfs(
        target_dir=TARGET_DIRECTORY,
        output_dir="./output_merged",
        output_prefix="merged_code",
        max_lines=2000
    )