"""
Roteiro da entrevista (specs/fase-mvp-2-criterios.md §1 e ensaia-ia › specs/fase-mvp-2-criterios.md §3).

Quem conta as perguntas e decide o fim é o servidor, não o LLM: o LLM só diz se a fala é a
próxima pergunta ou um aprofundamento, e o estado abaixo corrige o que ele errar.
"""

from dataclasses import dataclass
from typing import Any

from app.agents.interviewer import FalaEntrevistador, MotivoFim, TipoFala

TOTAL_PERGUNTAS = 7
MAX_RESPOSTAS = 20
MAX_APROFUNDAMENTOS = 1
ANTECEDENCIA_DESPEDIDA_SEGUNDOS = 60

BLOCOS = {
    1: "abertura",
    2: "experiência",
    3: "comportamental",
    4: "comportamental",
    5: "comportamental",
    6: "específica da vaga",
    7: "perguntas do candidato",
}


@dataclass
class EstadoRoteiro:
    fim_sessao: int
    numero_pergunta: int = 0
    aprofundamentos: int = 0
    respostas: int = 0
    # A fala atual do entrevistador já foi respondida pela pessoa?
    respondida: bool = False

    def descricao(self) -> str:
        """
        Linha de estado para o LLM. Diz o bloco exato da próxima pergunta: no teste de HML de
        18/12 o LLM pulou a pergunta específica da vaga e perguntou "tem alguma pergunta para
        nós?" na 6, deixando a 7 sem pergunta.
        """
        if self.numero_pergunta == 0:
            return f"Roteiro: a próxima fala é a pergunta 1 de {TOTAL_PERGUNTAS} ({BLOCOS[1]})."
        atual = f"pergunta {self.numero_pergunta} de {TOTAL_PERGUNTAS} ({BLOCOS[self.numero_pergunta]})"
        proxima = self.numero_pergunta + 1
        if proxima > TOTAL_PERGUNTAS:
            return f"Roteiro: a entrevista está na {atual}, a última. Se precisar, faça um aprofundamento dela."
        if proxima == TOTAL_PERGUNTAS:
            instrucao = 'A próxima pergunta é a 7: pergunte se a pessoa tem alguma pergunta para vocês.'
        else:
            instrucao = (
                f"A próxima pergunta é a {proxima} de {TOTAL_PERGUNTAS} ({BLOCOS[proxima]}). "
                'Não pergunte se a pessoa tem perguntas para vocês: isso só acontece na pergunta 7.'
            )
        if self.aprofundamentos >= MAX_APROFUNDAMENTOS:
            return f"Roteiro: a entrevista está na {atual} e já houve aprofundamento. {instrucao}"
        return f"Roteiro: a entrevista está na {atual}. Faça um aprofundamento desta pergunta se a resposta ficou vaga; senão, siga. {instrucao}"

    def registrar_resposta(self) -> None:
        self.respostas += 1
        self.respondida = True

    def motivo_fim(self, agora: int) -> MotivoFim | None:
        """Depois de uma resposta, se a próxima fala tem de ser a despedida, e por quê."""
        if self.numero_pergunta >= TOTAL_PERGUNTAS and self.respondida:
            return "roteiro"
        if self.respostas >= MAX_RESPOSTAS:
            return "turnos"
        if self.perto_do_fim(agora):
            return "tempo"
        return None

    def perto_do_fim(self, agora: int) -> bool:
        return agora >= self.fim_sessao - ANTECEDENCIA_DESPEDIDA_SEGUNDOS

    def aplicar(self, fala: FalaEntrevistador, refazendo: bool = False) -> TipoFala:
        """
        Registra a fala enviada e devolve o tipo final. `refazendo` = retomada que repete a
        pergunta sem resposta: não avança nada.
        """
        if fala.tipo == "despedida":
            return "despedida"
        self.respondida = False
        if refazendo and self.numero_pergunta > 0:
            return "aprofundamento" if self.aprofundamentos else "pergunta"
        if self.numero_pergunta == 0:
            self.numero_pergunta = 1
            return "pergunta"
        if fala.tipo == "aprofundamento" and self.aprofundamentos < MAX_APROFUNDAMENTOS:
            self.aprofundamentos += 1
            return "aprofundamento"
        if self.numero_pergunta >= TOTAL_PERGUNTAS:
            # Não existe pergunta 8: fica como aprofundamento da 7.
            self.aprofundamentos += 1
            return "aprofundamento"
        self.numero_pergunta += 1
        self.aprofundamentos = 0
        return "pergunta"

    @classmethod
    def de_turnos(cls, turnos_brutos: list[dict[str, Any]], fim_sessao: int) -> "EstadoRoteiro":
        """
        Reconstrói o estado de uma conversa salva no navegador. Turnos do entrevistador com
        `numeroPergunta`/`tipoFala` (salvos depois da Fase MVP-2) mandam; sem eles, cada fala
        conta como uma pergunta, até 7.
        """
        estado = cls(fim_sessao=fim_sessao)
        for turno in turnos_brutos:
            if turno.get("role") == "user":
                estado.registrar_resposta()
                continue
            estado.respondida = False
            numero, tipo = turno.get("numeroPergunta"), turno.get("tipoFala")
            if isinstance(numero, int) and 1 <= numero <= TOTAL_PERGUNTAS:
                if numero != estado.numero_pergunta:
                    estado.numero_pergunta, estado.aprofundamentos = numero, 0
                elif tipo == "aprofundamento":
                    estado.aprofundamentos += 1
            else:
                estado.numero_pergunta = min(estado.numero_pergunta + 1, TOTAL_PERGUNTAS)
                estado.aprofundamentos = 0
        return estado
