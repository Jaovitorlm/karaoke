import os
import subprocess
import sys
import time

import pytest

PAI = """
import subprocess, sys, time
from app import tunnel
filho = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
print(tunnel._die_with_me(filho), filho.pid, flush=True)
time.sleep(60)
"""


@pytest.mark.skipif(os.name != "nt", reason="job do Windows")
def test_tunel_morre_quando_o_karaoke_e_morto_a_forca():
    pai = subprocess.Popen([sys.executable, "-c", PAI], stdout=subprocess.PIPE, text=True)
    ok, pid = pai.stdout.readline().split()
    assert ok == "True"

    def vivo():
        out = subprocess.run(["tasklist", "/FI", f"PID eq {pid}", "/NH"], capture_output=True, text=True).stdout
        return pid in out
    assert vivo()
    pai.kill()                  # como fechar a janela no X: nada de atexit
    pai.wait()
    for _ in range(20):
        if not vivo():
            return
        time.sleep(0.2)
    pytest.fail("o processo filho continuou vivo")
