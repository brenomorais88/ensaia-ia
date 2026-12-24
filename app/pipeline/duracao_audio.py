"""
Duração de um áudio gravado pelo navegador, sem ffmpeg (fase-mvp-stt-criterios.md §2.3).

Só é usada quando o modelo de transcrição não devolve a duração. O `MediaRecorder` grava WebM
(Chrome, Firefox) ou MP4 (Safari); o WebM sai sem o campo de duração no cabeçalho, então a conta
vem do tempo do último bloco de áudio. Ogg usa a posição do último pacote. Formato que não der
para ler volta `None`, e quem chama decide o que fazer.
"""

_SEGMENT = 0x18538067
_CLUSTER = 0x1F43B675
_INFO = 0x1549A966
_TIMECODE_SCALE = 0x2AD7B1
_CLUSTER_TIMECODE = 0xE7
_SIMPLE_BLOCK = 0xA3
_BLOCK_GROUP = 0xA0
_BLOCK = 0xA1
_CONTAINERS = {_SEGMENT, _CLUSTER, _INFO, _BLOCK_GROUP}


def _vint(dados: bytes, pos: int, manter_marcador: bool) -> tuple[int, int, bool]:
    """Lê um inteiro de tamanho variável do EBML: (valor, novo pos, tamanho desconhecido)."""
    primeiro = dados[pos]
    tamanho = 1
    mascara = 0x80
    while tamanho <= 8 and not primeiro & mascara:
        mascara >>= 1
        tamanho += 1
    if tamanho > 8 or pos + tamanho > len(dados):
        raise ValueError("vint inválido")
    valor = primeiro if manter_marcador else primeiro & (mascara - 1)
    desconhecido = not manter_marcador and valor == mascara - 1
    for byte in dados[pos + 1 : pos + tamanho]:
        valor = (valor << 8) | byte
        if not manter_marcador and byte != 0xFF:
            desconhecido = False
    return valor, pos + tamanho, desconhecido


def _webm(dados: bytes) -> float | None:
    escala_ns = 1_000_000
    cluster_tc = 0
    maior_ms: int | None = None
    pos = 0
    while pos < len(dados):
        try:
            elemento, pos_tamanho, _ = _vint(dados, pos, manter_marcador=True)
            tamanho, inicio, desconhecido = _vint(dados, pos_tamanho, manter_marcador=False)
        except (ValueError, IndexError):
            break
        if elemento in _CONTAINERS:
            pos = inicio  # desce no elemento, com tamanho conhecido ou não
            continue
        fim = len(dados) if desconhecido else min(inicio + tamanho, len(dados))
        conteudo = dados[inicio:fim]
        if elemento == _TIMECODE_SCALE and conteudo:
            escala_ns = int.from_bytes(conteudo, "big") or escala_ns
        elif elemento == _CLUSTER_TIMECODE and conteudo:
            cluster_tc = int.from_bytes(conteudo, "big")
        elif elemento in (_SIMPLE_BLOCK, _BLOCK) and len(conteudo) >= 4:
            try:
                _, depois_trilha, _ = _vint(conteudo, 0, manter_marcador=False)
            except (ValueError, IndexError):
                depois_trilha = None
            if depois_trilha is not None and depois_trilha + 2 <= len(conteudo):
                relativo = int.from_bytes(conteudo[depois_trilha : depois_trilha + 2], "big", signed=True)
                instante = cluster_tc + relativo
                maior_ms = instante if maior_ms is None else max(maior_ms, instante)
        pos = fim
    if maior_ms is None:
        return None
    # O último bloco de Opus tem cerca de 20 ms; o tempo dele marca o começo, não o fim.
    return max(maior_ms * escala_ns / 1_000_000_000 + 0.02, 0.0)


def _ogg(dados: bytes) -> float | None:
    ultimo = dados.rfind(b"OggS")
    if ultimo < 0 or ultimo + 14 > len(dados):
        return None
    granulo = int.from_bytes(dados[ultimo + 6 : ultimo + 14], "little")
    if granulo <= 0 or granulo == 0xFFFFFFFFFFFFFFFF:
        return None
    return granulo / 48_000  # Opus usa sempre 48 kHz na posição do pacote


def medir(dados: bytes, mime_type: str) -> float | None:
    """Duração em segundos, ou `None` se o formato não for lido aqui."""
    try:
        if dados.startswith(b"\x1a\x45\xdf\xa3") or "webm" in mime_type:
            return _webm(dados)
        if dados.startswith(b"OggS") or "ogg" in mime_type:
            return _ogg(dados)
    except Exception:  # noqa: BLE001 - medir nunca pode derrubar o turno
        return None
    return None
