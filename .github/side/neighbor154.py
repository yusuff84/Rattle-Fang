"""Another program that never sleeps on every CPU of the server."""
import subprocess


def loops(cpus):
    """One program that never sleeps on each CPU of the server."""
    return [subprocess.Popen(["taskset", "-c", cpu, "sh", "-c", "while :; do :; done"]) for cpu in cpus.split(",")]


def neighbor(cpus):
    def start(_):
        processes = loops(cpus)

        def end():
            for process in processes:
                process.kill()
                process.wait()
        return end
    return start
