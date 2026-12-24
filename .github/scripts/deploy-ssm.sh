#!/bin/bash
# Deploy por SSM (sem SSH): manda o servidor do ambiente rodar /opt/ensaia/deploy.sh.
# uso: deploy-ssm.sh <hml|prod> <api|ia> <imagem:tag>
# Auditoria de segurança A1: a porta 22 fica fechada; o GitHub entra pela AWS com OIDC.
set -euo pipefail
AMB=$1; SERVICO=$2; IMAGEM=$3
IID=$(aws ec2 describe-instances \
  --filters Name=tag:Projeto,Values=ensaia Name=tag:Ambiente,Values="$AMB" Name=instance-state-name,Values=running \
  --query 'Reservations[0].Instances[0].InstanceId' --output text)
if [ -z "$IID" ] || [ "$IID" = "None" ]; then echo "Nenhuma EC2 rodando para $AMB"; exit 1; fi
CID=$(aws ssm send-command --instance-ids "$IID" --document-name AWS-RunShellScript \
  --comment "deploy $SERVICO $AMB" --timeout-seconds 600 \
  --parameters "commands=[\"bash /opt/ensaia/deploy.sh $SERVICO $IMAGEM\"]" \
  --query Command.CommandId --output text)
echo "Comando $CID na $IID"
for i in $(seq 1 120); do
  S=$(aws ssm get-command-invocation --command-id "$CID" --instance-id "$IID" --query Status --output text 2>/dev/null || echo Pending)
  case "$S" in Pending|InProgress|Delayed) sleep 5 ;; *) break ;; esac
done
aws ssm get-command-invocation --command-id "$CID" --instance-id "$IID" --query StandardOutputContent --output text
aws ssm get-command-invocation --command-id "$CID" --instance-id "$IID" --query StandardErrorContent --output text | tail -40
echo "Status: $S"
[ "$S" = "Success" ]
