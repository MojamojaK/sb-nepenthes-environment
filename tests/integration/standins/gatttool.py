"""Stands in for `gatttool -b <address> -I`, which switches the plugs.

Texts, colours and the way the prompt is drawn again are those of BlueZ 5.82 (attrib/interactive.c, client/display.c).
"""
import os
import sys
import termios
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from clockfile import ClockFile  # noqa: E402
from worldclient import World  # noqa: E402

address = sys.argv[sys.argv.index("-b") + 1]
world, clock = World(), ClockFile(os.environ["WORLD_CLOCK"])
connected = False
WRITE, READ = 0x0010, 0x000d
DESCRIPTORS = [(0x0001, "00002800-0000-1000-8000-00805f9b34fb"), (0x000c, "00002803-0000-1000-8000-00805f9b34fb"),
               (READ, "cba20003-224d-11e6-9fb8-0002a5d5c51b"), (0x000e, "00002902-0000-1000-8000-00805f9b34fb"),
               (WRITE, "cba20002-224d-11e6-9fb8-0002a5d5c51b")]

# readline switches the terminal's own echo off and echoes by itself
attributes = termios.tcgetattr(0)
attributes[3] &= ~termios.ECHO
termios.tcsetattr(0, termios.TCSANOW, attributes)


def prompt():
    shown = f"\x1b[0;94m[{address}]\x1b[0m" if connected else f"[{address}]"
    sys.stdout.write(f"\r\x1b[K{shown}[LE]> ")
    sys.stdout.flush()


def say(text):
    sys.stdout.write("\r\x1b[K" + text + "\n")
    prompt()


def stay_silent(polls):
    """Lets the time pass once the program waits for the answer; earlier, its wait would only begin after that time."""
    while clock.polls() == polls and os.getppid() != 1:
        time.sleep(0.002)
    world.ask("silence")


prompt()
for line in iter(sys.stdin.readline, ""):
    before = clock.polls()
    sys.stdout.write(line)
    sys.stdout.flush()  # the program reads this echo and then waits again
    words = line.split()
    if not words:
        prompt()
    elif words[0] == "connect":
        say(f"Attempting to connect to {address}")
        answer = world.ask("connect", address=address)["answer"]
        if answer == "ok":
            connected = True
            say("Connection successful")
        elif answer == "silent":
            stay_silent(before)
        else:
            say(f"\x1b[0;91mError: \x1b[0m{answer}")
    elif words[0] == "char-desc":
        if world.ask("describe", address=address)["answer"] == "ok":
            for handle, uuid in DESCRIPTORS:
                say(f"handle: 0x{handle:04x}, uuid: {uuid}")
        else:
            stay_silent(before)
    elif words[0] == "char-write-cmd":
        assert int(words[1], 16) == WRITE, "written to the wrong handle"
        world.ask("write", address=address, value=words[2])
        prompt()
    elif words[0] == "char-read-uuid":
        value = world.ask("read", address=address)["answer"]
        say(f"handle: 0x{READ:04x} \t value: {value} " if value else
            "\x1b[0;91mError: \x1b[0mRead characteristics by UUID failed: Attribute can't be read")
    elif words[0] == "quit":
        break
