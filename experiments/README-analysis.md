# Análise dos experimentos — POI 5.2

## Execução

```powershell
python -m pip install -r requirements-analysis.txt
python analyze_results.py --input .\results\final --output .\analysis
```

Não requer conexão com o cluster, SSH ou execução adicional de testes. O script verifica os 15 cenários e compara as contagens de requisições e falhas com os arquivos Locust e completed.json. Também compara a quantidade de coletas, os identificadores dos cenários e os estágios registrados. A saída é sobrescrita ao executar novamente.

## Arquivos gerados

- `summary.csv`: resultados por cenário (requisições, falhas, latência, vazão, réplicas, recursos e eventos).
- `by_stage.csv`: resultados de desempenho para cada estágio e cenário.
- `timeline.csv`: amostras temporais de recursos, réplicas, cobertura das métricas e recomendações.
- `pods.csv`: observações dos recursos declarados por Pod, valores efetivos reportados pelo status quando disponíveis, UID e reinicializações.
- `pod_usage_unique.csv`: métricas individuais por Pod, deduplicadas por UID e timestamp do Metrics Server.
- `events.csv`: eventos associados aos autoscalers e Pods da aplicação, com tempos relativos ao teste.
- `failures.csv`: mensagens originais das requisições com falha.
- `validation.csv`: validação da coleta e duração observada.
- `figures/`: quatro figuras por aplicação, cobrindo desempenho por demanda, utilização de CPU/memória, réplicas e recursos do VPA.

## Convenções de cálculo

- A latência média e os percentis são calculados a partir das requisições individuais, incluindo as falhas. O percentil usa interpolação linear do pandas, por isso pode diferir do percentil aproximado do CSV agregado do Locust. Também são exportadas métricas restritas às requisições bem-sucedidas.
- `rps` = total de requisições / duração planejada; `goodput` = requisições bem-sucedidas / duração planejada. O cenário completo usa 480 s (incluindo 60 s de recuperação); cada estágio usa sua duração nominal. Os registros são atribuídos ao estágio em que a requisição começou, inclusive quando termina em outro estágio. Portanto, a vazão por estágio é uma taxa normalizada por início, não uma contagem de respostas concluídas no intervalo. A vazão calculada pelo Locust usa outro denominador e é exportada separadamente. Os gráficos de desempenho omitem a recuperação, etapa de demanda-alvo zero; requisições residuais continuam presentes nos CSVs e na análise global.
- CPU é expressa em millicores; memória em MiB. Os requests e limits são somados sobre os Pods ativos (não em terminação, Failed ou Succeeded). A recomendação do VPA é por container. A contagem de réplicas desejadas e prontas vem do Deployment.
- Os timestamps do Kubernetes são corrigidos pela diferença de relógio registrada em run_info.json. O gráfico de utilização mostra a soma disponível no instante da consulta, somente quando há métricas para todos os Pods ativos e os timestamps de medição estão no intervalo experimental. Ausência de métrica fica em branco (NaN), não zero. As médias de utilização usam apenas combinações inéditas de (UID, timestamp) entre as coletas completas no intervalo, e os máximos são máximos observados, não picos contínuos. As medições de diferentes Pods podem ter janelas distintas e não formam uma série perfeitamente sincronizada. Os dados por Pod permitem inspecionar a janela original.
- As amostras repetidas permanecem no gráfico temporal para representar o que estava disponível na API; não são tratadas como novas medições no resumo de utilização. O intervalo de consulta de 15 s não equivale à frequência de atualização do Metrics Server. A média de requests usa os snapshots dentro do teste, não integração exata de recurso-tempo.
- Eventos são associados aos UIDs observados ou ao nome de Pod da aplicação, com filtro temporal. A contagem de evicções VPA e redimensionamentos concluídos usa os eventos iniciados no teste. A presença de um evento de resize, a preservação de UID e a alteração de recursos confirmam a atualização in-place. A ausência de eventos não prova que nada ocorreu entre coletas.
- Os testes são de concorrência fechada, com pacing de 3 s e timeout de 10 s; o volume de requisições não é fixo entre os cenários. Uma execução por configuração, janelas curtas, nó único e sequência fixa limitam generalização e atribuição causal. Não há testes estatísticos inferenciais. Os resultados não demonstram convergência de longo prazo do VPA.
