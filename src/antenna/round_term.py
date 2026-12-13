"""Trusted POSIX display and hold capture; no access to session files."""
import os
import select
import signal

from antenna.engine import HoldMachine
from antenna.sources import OsEntropySource
from antenna.tui import TermFrontEnd, Unsupported, parse_events


class Reader:
    def __init__(self, terminal, clock):
        self.terminal = terminal
        self.clock = clock
        self.source = OsEntropySource()
        if (self.source.name, self.source.generation) != ('os_entropy', 'csprng_on_demand'):
            raise Unsupported('round source does not match the neutral pin')
        self.pending = b''
        self.down = False

    def read(self, timeout):
        fd = self.terminal.fd_in
        if not select.select([fd], [], [], timeout)[0]:
            return b''
        chunk = os.read(fd, 65536)
        if not chunk:
            raise EOFError
        return chunk

    def __call__(self, target, hi, lo, q_index, attempt_id):
        machine = HoldMachine(self.source, self.clock, hold_bits=100, bits_per_second=20,
                              max_lateness_ms=40, input_modes=['keyboard'])
        write = self.terminal._write
        write(f'\033[2J\033[HANTENNA   real samples / neutral decoder   {q_index+1}/10   '
              f'attempt {attempt_id+1}/3\r\n\r\nYour word: {target}\r\n\r\n'
              f'HI   {"  ".join(sorted(hi))}\r\n\r\nLO   {"  ".join(sorted(lo))}\r\n\r\n'
              'Find your word. Intend its side. Hold Space until RELEASE.\r\n'
              'Esc pauses and uses this attempt. No word prediction.\r\n')
        if self.down:
            write('RELEASE Space first, then press again.\r\n')
        buffered_tail = False
        interrupt = None
        draining = True
        stale_tail = False
        try:
            while not machine.outcome:
                due = machine.next_wakeup_ns()
                timeout = None if due is None else max(0, (due-self.clock.monotonic_ns())/1e9)
                chunk = self.read(0 if draining or buffered_tail else timeout)
                buffered_tail = False
                if draining and not chunk:
                    draining = False
                    stale_tail = bool(self.pending)
                    write('Ready.\r\n')
                    continue
                buffered = bytearray(self.pending)
                while chunk:
                    buffered.extend(chunk)
                    chunk = self.read(0)
                events, self.pending = parse_events(bytes(buffered))
                for event in events:
                    stale = draining or stale_tail
                    stale_tail = False
                    if event == ('focus', False):
                        interrupt = 'focus_lost'
                        machine.focus_out()
                    elif event == ('ctrl_c',):
                        interrupt = interrupt or 'pause'
                        machine.close()
                    elif event[0] == 'key':
                        _, code, mods, kind = event
                        ctrl = (mods-1) & 4
                        if kind == 1 and (code == 27 or (ctrl and code in (99, 100))):
                            interrupt = interrupt or 'pause'
                            machine.close()
                        elif code == 32 and kind == 3:
                            self.down = False
                            machine.release('keyboard')
                        elif code == 32 and kind == 1 and not ctrl and not self.down:
                            self.down = True
                            if not stale:
                                machine.press('keyboard')
                            else:
                                write('Release Space and press again.\r\n')
                if self.pending and not draining and not machine.outcome:
                    # A fragmented release may precede the next sample. Never
                    # credit time spent waiting for the rest of its sequence.
                    more = self.read(0.04)
                    if not more:
                        machine.close()
                    else:
                        self.pending += more
                        buffered_tail = True
                        # Parse immediately, without another blocking read.
                        continue
                before = len(machine.bits)
                machine.tick()
                if len(machine.bits) != before and len(machine.bits) % 10 == 0:
                    write(f'\rHolding  {len(machine.bits)}%')
        except (EOFError, KeyboardInterrupt):
            machine.close()
        out = machine.outcome
        assert out is not None
        if self.down and out.reason in (None, 'timing'):
            write('\rRELEASE Space now.\033[K')
            # A new press cannot start another measurement while Space remains down.
        reasons = {'release': 'early', 'timing': 'late', 'window_closed': 'pause'}
        reason = reasons.get(out.reason, out.reason) if out.reason else None
        return ''.join(map(str, out.bits)), out.offsets_us, interrupt or reason


def sit(run, dd, rid, clock):
    terminal = TermFrontEnd()
    reader = Reader(terminal, clock)
    def interrupt(*_):
        raise KeyboardInterrupt
    previous = {}
    try:
        for sig in (signal.SIGTERM, signal.SIGHUP):
            previous[sig] = signal.signal(sig, interrupt)
        terminal.enter()
        return run(dd, rid, reader)
    finally:
        terminal.exit()
        for sig, handler in previous.items():
            signal.signal(sig, handler)
