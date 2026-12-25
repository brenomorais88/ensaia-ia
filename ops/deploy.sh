#!/bin/bash
# Sobe a imagem de um serviço no servidor (HML ou PROD), chamado pelo deploy-ssm.sh do CI.
# uso: deploy.sh <api|ia> <imagem:tag>
# Lê /opt/ensaia/deploy.conf: AMB, REDE, ENV_API, ENV_IA, LOG_PREFIX, MEM_API, MEM_IA, CPU_IA.
set -euo pipefail
SERVICO=$1; IMAGEM=$2
. /opt/ensaia/deploy.conf
AWS=/snap/bin/aws; [ -x "$AWS" ] || AWS=$(command -v aws)
login() { "$AWS" ssm get-parameter --region sa-east-1 --name "$3" --with-decryption --query Parameter.Value --output text | docker login "$1" -u "$2" --password-stdin >/dev/null 2>&1 || echo "aviso: login em $1 falhou (token expirado?); uso a imagem local se existir"; }
case "$SERVICO" in
  api) NOME=ensaia-api; PORTA=8080; ENVF=$ENV_API; GRUPO=$LOG_PREFIX/api; LIM="--memory=$MEM_API"; REG=docker.io
       login docker.io brenomorais88 /ensaia/ci/dockerhub-token ;;
  ia)  NOME=ensaia-ia; PORTA=8081; ENVF=$ENV_IA; GRUPO=$LOG_PREFIX/voz; LIM="--memory=$MEM_IA --cpus=$CPU_IA"; REG=ghcr.io
       login ghcr.io brenomorais88 /ensaia/ci/ghcr-token ;;
  *) echo "serviço desconhecido: $SERVICO"; exit 2 ;;
esac
if [ -x /opt/ensaia/render-env.sh ]; then /opt/ensaia/render-env.sh; fi
docker pull "$IMAGEM" || docker image inspect "$IMAGEM" >/dev/null
docker logout "$REG" >/dev/null 2>&1 || true
docker rm -f "$NOME" >/dev/null 2>&1 || true
# Auditoria M7: porta só em 127.0.0.1; de fora, só pelo Nginx.
docker run -d --name "$NOME" --restart=always --network "$REDE" --env-file "$ENVF" \
  --log-driver=awslogs --log-opt awslogs-region=sa-east-1 --log-opt awslogs-group="$GRUPO" \
  --log-opt awslogs-create-group=true --log-opt awslogs-stream="$NOME" --log-opt mode=non-blocking \
  --log-opt max-buffer-size=4m $LIM -p 127.0.0.1:$PORTA:$PORTA "$IMAGEM" >/dev/null
for i in $(seq 1 45); do
  if curl -fs "http://127.0.0.1:$PORTA/health" >/tmp/health.json 2>/dev/null; then
    echo "Health OK ($NOME, $AMB, tentativa $i): $(cat /tmp/health.json)"; exit 0
  fi
  sleep 2
done
echo "Health check falhou ($NOME)"; docker ps -a --filter name="$NOME"; docker logs "$NOME" --tail 80 2>&1 || true
exit 1
