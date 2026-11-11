"""Os testes nunca tocam na biblioteca de verdade: KARAOKE_LIBRARY aponta para uma pasta temporária
antes de qualquer módulo do app ser importado (app.config cria a pasta ao importar)."""
import os
import tempfile

_tmp = tempfile.mkdtemp(prefix="karaoke-tests-")
os.environ["KARAOKE_LIBRARY"] = os.path.join(_tmp, "library")
os.environ["KARAOKE_MODELS"] = os.path.join(_tmp, "models")
