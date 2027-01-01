"""Stands in for bluepy-helper, the C program bluepy starts for a scan. Format: bluepy 1.3.0, bluepy-helper.c."""
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from clockfile import ClockFile  # noqa: E402
from worldclient import World  # noqa: E402

world, clock = World(), ClockFile(os.environ["WORLD_CLOCK"])


def say(*fields):
    sys.stdout.write("\x1e".join(fields) + "\n")
    sys.stdout.flush()


def taken_in(before):
    """Waits until the scanner asks for more. Lines sent faster would sit unseen in its buffer."""
    give_up = time.monotonic() + 60
    while clock.polls() == before:
        if os.getppid() == 1 or time.monotonic() > give_up:
            sys.exit(1)
        time.sleep(0.0005)
    return clock.polls()


print("# bluepy-helper stand-in")
adapter_off = False
for line in iter(sys.stdin.readline, ""):
    command = line.strip()
    if command == "quit":
        break
    if command == "scanend" and adapter_off:
        say("rsp=$mgmt", "code=$mgmterr", "estat=hB", "emsg='Rejected")
        continue
    if command != "scan":
        say("rsp=$mgmt", "code=$success")
        continue
    answer = world.ask("scan")
    if "error" in answer:
        status, message = answer["error"]
        adapter_off, polls = True, clock.polls()
        say("rsp=$mgmt", "code=$mgmterr", f"estat=h{status:X}", f"emsg='{message}")
        taken_in(polls)  # bluepy takes no notice of this answer and listens to the silence
        world.ask("scanned")
        continue
    polls = clock.polls()
    say("rsp=$mgmt", "code=$success")
    polls = taken_in(polls)
    for address, data in answer["adverts"]:
        say("rsp=$scan", f"addr=b{address}", "type=h1", "rssi=h3C", "flag=h0", f"d=b{data}")
        polls = taken_in(polls)
    world.ask("scanned")
    say("rsp=$stat", "state=$scan", "dst='", "mtu=h0", "sec='low")
