import sys
from todo_controller import add_task, list_tasks, mark_task_done, remove_task

def print_help():
    """
    Prints usage instructions.
    """
    help_text = """
Usage:
  python main.py add "Task description"
  python main.py list
  python main.py done <task_index>
  python main.py remove <task_index>
"""
    print(help_text)

def main():
    if len(sys.argv) < 2:
        print_help()
        return

    command = sys.argv[1].lower()

    if command == "add":
        if len(sys.argv) < 3:
            print("Please provide a task description.")
        else:
            description = " ".join(sys.argv[2:])
            add_task(description)
    elif command == "list":
        list_tasks()
    elif command == "done":
        if len(sys.argv) < 3 or not sys.argv[2].isdigit():
            print("Please provide a valid task index.")
        else:
            mark_task_done(int(sys.argv[2]))
    elif command == "remove":
        if len(sys.argv) < 3 or not sys.argv[2].isdigit():
            print("Please provide a valid task index.")
        else:
            remove_task(int(sys.argv[2]))
    else:
        print("Unknown command.")
        print_help()

if __name__ == "__main__":
    main()
