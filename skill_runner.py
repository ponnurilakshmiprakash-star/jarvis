"""Runs one learnt skill (skills/*.py) in its own process: JARVIS sends the arguments as JSON on stdin and reads
{"result": ...} or {"error": ...} from the last line of stdout. See skills.py."""
import importlib.util
import io
import json
import sys


def main():
    path = sys.argv[1]
    args = json.loads(sys.stdin.read() or "{}")
    real_stdout, sys.stdout = sys.stdout, io.StringIO()  # a stray print() mustn't break the reply
    try:
        spec = importlib.util.spec_from_file_location("learnt_skill", path)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        result = {"result": str(module.run(**args))}
    except Exception as e:
        result = {"error": f"{type(e).__name__}: {e}"}
    sys.stdout = real_stdout
    print(json.dumps(result, ensure_ascii=False))


if __name__ == "__main__":
    main()
