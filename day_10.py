import argparse
import os
import platform
import queue
import re
import subprocess
import sys
import threading
import time

IS_WINDOWS = platform.system() == "Windows"

if not IS_WINDOWS:
    try:
        import pty
        import select

        HAS_PTY = True
    except ImportError:
        HAS_PTY = False
else:
    HAS_PTY = False


class Color:
    RESET = "\033[0m"
    DIM = "\033[2m"
    RED = "\033[91m"
    GREEN = "\033[92m"
    YELLOW = "\033[93m"
    BLUE = "\033[94m"
    CYAN = "\033[96m"
    WHITE = "\033[97m"
    BOLD = "\033[1m"


def color_text(text, color):
    return f"{color}{text}{Color.RESET}"


MODEL = "qwen2.5:3b"


def check_ollama():
    try:
        result = subprocess.run(
            ["ollama", "list"], capture_output=True, text=True, timeout=5
        )
        if result.returncode != 0:
            return False, "ollama not running. Run: ollama serve"
        if "qwen2.5" not in result.stdout.lower():
            return False, "Model missing. Run: ollama pull qwen2.5:3b"
        return True, "ok"
    except FileNotFoundError:
        return False, "ollama not installed. Get it from https://ollama.com"
    except Exception as e:
        return False, str(e)


def ask_llm_for_fix(error_text):
    prompt = build_llm_prompt(error_text)

    try:
        result = subprocess.run(
            ["ollama", "run", MODEL, prompt], capture_output=True, text=True, timeout=30
        )
        suggestion = result.stdout.strip()
        return suggestion
    except subprocess.TimeoutExpired:
        return "[LLM timeout — error too complex]"
    except Exception as e:
        return f"[LLM error: {e}]"


def build_llm_prompt(error_text):
    return f"""You are a terminal error fixer. A command just produced this error:

        {error_text}

        Give ONE specific fix in 1-2 sentences. If a command would fix it, show the exact command.
        Be concise. No greetings, no explanations of what the error means — just the fix.
    """


ERROR_PATTERNS = [
    r"Traceback \(most recent call last\)",
    r"Error:",
    r"Exception:",
    r"ModuleNotFoundError",
    r"ImportError",
    r"NameError",
    r"SyntaxError",
    r"TypeError",
    r"ValueError",
    r"KeyError",
    r"AttributeError",
    r"FileNotFoundError",
    r"command not found",
    r"No such file or directory",
    r"permission denied",
    r"cannot access",
    r"FAILED",
    r"FATAL",
]

ERROR_REGEX = re.compile("|".join(ERROR_PATTERNS), re.IGNORECASE)


def is_error_line(line):
    if not line or not line.strip():
        return False
    return bool(ERROR_REGEX.search(line))


fix_cache = {}


def get_cached_fix(error_text):
    key = error_text[:80].strip()
    return fix_cache.get(key)


def cache_fix(error_text, fix):
    key = error_text[:80].strip()
    fix_cache[key] = fix


def reader_thread(stream, output_queue, stream_name):
    try:
        for line in iter(stream.readline, ""):
            if not line:
                break
            output_queue.put((stream_name, line))
    except Exception as e:
        output_queue.put(("error", f"[reader thread error: {e}]\n"))
    finally:
        try:
            stream.close()
        except Exception:
            pass


def run_with_brain(command):
    print(color_text(f"\n┌─ TerminalBrain wrapping: ", Color.CYAN), end="")
    print(color_text(" ".join(command), Color.BOLD))
    print(color_text("│ stdout = white | stderr = red | brain = cyan", Color.DIM))
    print(color_text("└─" + "─" * 50, Color.CYAN))
    print()

    try:
        process = subprocess.Popen(
            command,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            bufsize=1,
            universal_newlines=True,
        )
    except FileNotFoundError:
        print(color_text(f"Command not found: {command[0]}", Color.RED))
        suggestion = ask_llm_for_fix(f"command not found: {command[0]}")
        print(color_text(f"\n🧠 Brain: {suggestion}\n", Color.CYAN))
        return
    except Exception as e:
        print(color_text(f"Failed to start process: {e}", Color.RED))
        return

    output_queue = queue.Queue()

    stdout_thread = threading.Thread(
        target=reader_thread, args=(process.stdout, output_queue, "stdout"), daemon=True
    )
    stderr_thread = threading.Thread(
        target=reader_thread, args=(process.stderr, output_queue, "stderr"), daemon=True
    )
    stdout_thread.start()
    stderr_thread.start()

    error_buffer = []
    in_error_block = False
    error_count = 0
    llm_calls = 0
    cache_hits = 0

    while True:
        try:
            stream_name, line = output_queue.get(timeout=0.1)
        except queue.Empty:
            if process.poll() is not None and output_queue.empty():
                break
            continue

        if stream_name == "stdout":
            print(color_text(line.rstrip(), Color.WHITE))

            if in_error_block and error_buffer:
                handle_error_block(error_buffer)
                error_buffer = []
                in_error_block = False

        elif stream_name == "stderr":
            print(color_text(line.rstrip(), Color.RED))

            if is_error_line(line):
                in_error_block = True
                error_count += 1

            if in_error_block:
                error_buffer.append(line)

    stdout_thread.join(timeout=1)
    stderr_thread.join(timeout=1)

    if error_buffer:
        handle_error_block(error_buffer)

    print()
    print(color_text("─" * 52, Color.DIM))
    exit_code = process.returncode
    status_color = Color.GREEN if exit_code == 0 else Color.RED
    print(color_text(f"Exit code: {exit_code}", status_color))
    print(color_text(f"Errors detected: {error_count}", Color.DIM))
    print(color_text(f"LLM calls: {llm_calls} | cache hits: {cache_hits}", Color.DIM))


def handle_error_block(lines):
    error_text = "".join(lines).strip()
    if not error_text:
        return

    cached = get_cached_fix(error_text)
    if cached:
        print()
        print(color_text(f"🧠 Brain (cached): {cached}", Color.CYAN))
        print()
        return

    print()
    print(color_text("🧠 Brain analyzing...", Color.CYAN), end="", flush=True)

    fix = ask_llm_for_fix(error_text)

    print("\r" + " " * 30 + "\r", end="")

    print(color_text(f"🧠 Brain: {fix}", Color.CYAN))
    print()

    cache_fix(error_text, fix)


def main():
    parser = argparse.ArgumentParser(
        description="TerminalBrain — wrap a command and analyze its errors with a local LLM"
    )
    parser.add_argument(
        "command",
        nargs="+",
        help="The command to run (e.g. 'python script.py' or 'ls /tmp')",
    )
    args = parser.parse_args()

    ok, msg = check_ollama()
    if not ok:
        print(color_text(f"ERROR: {msg}", Color.RED))
        sys.exit(1)

    print(color_text("✓ ollama ready", Color.GREEN))
    print(color_text(f"  Model: {MODEL}", Color.DIM))
    print(color_text(f"  Platform: {platform.system()}", Color.DIM))
    print(color_text(f"  pty available: {HAS_PTY}", Color.DIM))

    run_with_brain(args.command)


if __name__ == "__main__":
    if len(sys.argv) < 2:
        print()
        print("TerminalBrain — wrap a command and get AI fix suggestions")
        print()
        print("Usage:")
        print("  python day_10.py <command> [args...]")
        print()
        print("Try one of these to test:")
        print('  python day_10.py "import nonexistent_module"')
        print("  python day_10.py ls /nonexistent_directory")
        print('  python day_10.py "print(undefined_var)"')
        print()
        sys.exit(0)

    main()
