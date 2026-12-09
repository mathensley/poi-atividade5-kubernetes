# Atividade 5.2 — Experimentos HPA e VPA

## Pré-requisitos

Dado que VM já possua o cluster Minikube, Metrics Server 0.9.0 e VPA 1.8.1 instalados. Os manifestos originais `k8s/{cpu,memory,io}.yaml` e as políticas `autoscaling/{hpa,vpa}/policy-{1,2}/{cpu,memory,io}.yaml` devem existir em `/home/ubuntu/poi-atividade5-grupo25` na VM.

No host, execute com o ambiente virtual Python e OpenSSH Client (`ssh` e `scp`). Configure uma chave SSH autorizada para `ubuntu@150.165.85.77`, porta 2225, e confirme manualmente a identidade do servidor antes da automação. O gerador de carga e os arquivos de resultados ficam no host. O acesso SSH é usado apenas para administração do cluster e coleta de métricas. Nenhuma chave privada precisa ser enviada ao repositório.

```powershell
python -m pip install -r requirements-experiments.txt
python run_experiments.py --identity "$HOME\.ssh\poi-lsd" --smoke --apps cpu --scenarios baseline
python run_experiments.py --identity "$HOME\.ssh\poi-lsd" --resume
```

Se o cliente SSH utilizar uma chave padrão ou um agente já configurado, omita `--identity`. Use `--remote-root` caso a pasta na VM seja diferente.

O modo `--smoke` utiliza 55 segundos de carga e salva seus resultados separadamente em `results/smoke`. O modo normal executa 15 cenários de 480 segundos, sequencialmente, em `results/final`. Cada aplicação usa os níveis de concorrência calibrados: CPU e I/O 1/3/8, memória 1/4/10, pacing de 3 s, timeout de 10 s. As fases são 90/90/180/60/60 segundos (baixa, média, alta, baixa, recuperação). A geração de carga é fechada, com concorrência controlada, não uma taxa fixa de chegada.

A automação valida os manifestos presentes na VM, remove apenas as políticas conhecidas do grupo, restaura uma réplica e recursos originais, configura a política correspondente e inicia a coleta antes do Locust. Para VPA, exclui checkpoints associados às políticas do grupo e reinicia o Recommender e o Updater para reduzir a influência do histórico. Esse procedimento assume o backend padrão de checkpoints, sem Prometheus externo. O Metrics Server continua funcionando e pode fornecer métricas referentes à janela anterior. A restauração é repetida ao término de cada cenário, inclusive em caso de erro quando a conexão SSH permanece disponível.

A opção `--resume` pula cenários com `completed.json`. Tentativas incompletas são preservadas com sufixo `_previous_...`. Falhas HTTP não interrompem os testes; erros de infraestrutura/coleta interrompem a execução. Consulte os logs antes de retomar. Se perder acesso SSH, confirme manualmente que não há política ativa e restaure os recursos originais antes de prosseguir.

## Arquivos produzidos

Cada diretório de cenário contém `requests.csv` (uma linha por requisição, inclusive falhas), `locust_*` (estatísticas e histórico), `kubernetes.jsonl` (coletas com timestamps, uso de recursos, pods, deployments, HPA, VPA e eventos), `load_profile.json` (marcos temporais), `run_info.json` (estimativa de diferença entre relógios), `completed.json` (indicador de execução concluída) e logs. Utilize os timestamps de medição do Metrics Server e deduplique medições repetidas. A métrica de memória é o working set exposto pelo Metrics Server, não o máximo entre consultas.

## Instalação reproduzível dos componentes

```bash
minikube addons enable metrics-server
kubectl rollout status deployment/metrics-server -n kube-system --timeout=180s
mkdir -p ~/tools
cd ~/tools
git clone --depth 1 --branch vertical-pod-autoscaler-1.8.1 https://github.com/kubernetes/autoscaler.git
cd autoscaler/vertical-pod-autoscaler
./hack/vpa-up.sh
kubectl get deployment -n kube-system
kubectl get apiservice v1beta1.metrics.k8s.io
kubectl get crd | grep verticalpodautoscaler
```