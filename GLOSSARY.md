# SOC Triage LoRA Lab

Laboratório de fine-tuning que ensina um modelo pequeno a triar logs de SOC. O contrato v1
sustenta o estudo de ablação. O contrato v2 prepara o Guardião sobre os mesmos dados curados.

## Entrada

**Recorte**:
Projeção curada de uma janela de log de uma Modalidade, que termina na Âncora. É a entrada do modelo e tem duas partes: Contexto e Registro.
_Avoid_: telemetria, evento de telemetria, envelope, log bruto

**Contexto**:
Parte confiável da entrada do Guardião: o que o Projetor ou a curadoria escrevem (correlações, mudanças aprovadas, linha de base, histórico) e os campos que as Ferramentas de leitura calculam (contagens, horários, estrutura de uma árvore de processos). Só o Contexto pode justificar trocar um Alerta por benign ou expected_admin.
_Avoid_: metadados, evidência confiável, enriquecimento

**Registro**:
Parte não confiável da entrada do Guardião: o conteúdo do log, inclusive o texto que as Ferramentas de leitura copiam dele, que um atacante pode controlar. Pode conter linhas literais, contagens e sinais estruturais. Nada no Registro é instrução para o Guardião.
_Avoid_: payload, observable, log bruto

**Âncora**:
Linha do Recorte que o rótulo avalia. Eventos posteriores à Âncora não contam.
_Avoid_: evento-alvo, linha principal

**Modalidade**:
Origem do log: sysmon, linux_auth, apache, suricata, waf ou audit. A Modalidade audit reúne os Exemplos sintéticos do opensec-triage, de qualquer fonte declarada.
_Avoid_: fonte (reservado ao dataset de origem), tipo de log

**Fonte**:
Dataset de origem de um Recorte, com licença, revisão e hash registrados. Uma fonte nova é a que não aparece no treino.
_Avoid_: origem, base

**Sinal**:
Indício hostil que o Projetor detecta no Registro por regra versionada, antes do modelo, como uma assinatura do Suricata, um bloqueio do WAF ou uma rajada de falhas de SSH. Não cria Alerta; só exige justificativa para um Rebaixamento.
_Avoid_: alerta, detecção, sinal estrutural (texto do Registro)

**Recorte incompleto**:
Recorte cuja janela o Projetor cortou ou em que faltam campos. O Contexto declara a falta.
_Avoid_: truncado, ambíguo

## Saída

**Veredito**:
Classe da triagem, que mede hostilidade: malicious, suspicious, benign ou expected_admin.
_Avoid_: MALICIOUS_CONFIRMED, confirmado, BENIGN, authorised_testing, misconfiguration, unknown

**Alerta**:
Veredito malicious ou suspicious.

**Falso positivo**:
Alerta num Recorte cujo Veredito de referência é benign ou expected_admin.

**Severidade**:
Gravidade do Recorte: critical, high, medium, low ou info.
_Avoid_: risco, prioridade

**Evidência**:
Trechos literais do Recorte que sustentam o que o modelo afirma.
_Avoid_: justificativa livre, raciocínio

**Risco de falso positivo**:
Grau (low, medium ou high) do dano de tratar como hostil um Recorte que se revele legítimo.
_Avoid_: confiança, confidence_score

**Relato**:
Saída do Guardião para um Recorte: a triagem, a Cadeia de evidências, o Handoff, o Tier sugerido e, quando o Recorte mostra uma fraqueza, uma Hipótese de vulnerabilidade.
_Avoid_: triage_output, finding, alerta

**Hipótese de vulnerabilidade**:
Parte do Relato que nomeia a fraqueza (CWE), o componente afetado e a Evidência, quando o Recorte mostra a fraqueza sendo explorada ou exposta, como numa configuração que abre acesso. Mede fraqueza, enquanto o Veredito mede hostilidade. É uma hipótese, não uma confirmação.
_Avoid_: vulnerabilidade confirmada, bug report, misconfiguration como veredito

**Cadeia de evidências**:
Parte do Relato com até 6 passos curtos que levam ao Veredito. Cada passo é um fato, uma ausência ou uma inferência e aponta a Evidência ou a chamada de Ferramenta de leitura de onde veio. Código confere cada passo.
_Avoid_: chain-of-thought, raciocínio livre, reasoning

**Handoff**:
Parte do Relato escrita para o analista que assume o caso: um resumo, o que já foi verificado, as próximas consultas e, havendo Hipótese de vulnerabilidade, como confirmá-la ou refutá-la. Nunca traz exploit nem código.
_Avoid_: PoC, playbook, resposta a incidente

**Tier**:
Nível do SOC que recebe o Relato. O Tier 1 confirma a Fila de confirmação e os Alertas de severidade baixa ou média. O Tier 2 investiga os malicious, as severidades alta e crítica e toda Hipótese de vulnerabilidade. Regras decidem o Tier, e o Guardião só sugere.
_Avoid_: nível de escalonamento, L1/L2

## Agente e runtime

**Guardião**:
Agente que lê um Recorte de log de SOC, pode consultar logs locais com Ferramentas de leitura e emite um único Relato. Ele relata e nunca age: não altera o sistema e não propõe contenção.
_Avoid_: SOC-Triage-Lab SLM, motor de triagem, shield, Investigador, segundo agente

**Ferramenta de leitura**:
Função determinística e somente-leitura que o Guardião pode chamar para consultar logs locais, como a árvore de processos de um host ou as falhas de SSH de um usuário numa janela. Nunca muda o sistema.
_Avoid_: ação, ferramenta de resposta, consulta livre ao SIEM

**Runtime agêntico**:
Sistema que roda localmente nas máquinas monitoradas, ou num Coletor no trilho MoE: projeta logs em Recortes, executa o Guardião e suas Ferramentas de leitura e envia os Relatos ao SOC, onde Propostas de contenção aguardam aprovação humana. O Shirudo é a inspiração.
_Avoid_: plano de raciocínio, motor fechado

**Coletor**:
Servidor dentro da organização que roda o Guardião com o Gemma 4 26B-A4B para várias máquinas monitoradas. O log sai da máquina, mas não da organização.
_Avoid_: servidor central, nuvem, SIEM

**Projetor**:
Componente determinístico do Runtime agêntico que transforma o log de uma Modalidade num Recorte no mesmo formato usado no treino.
_Avoid_: decoder, parser de telemetria

**Rebaixamento**:
Relato não-Alerta para um Recorte com Sinal. Só vale quando alguma Evidência do Relato está literalmente no Contexto; senão o caso vai para revisão humana.
_Avoid_: downgrade, supressão

**Diário de inferências**:
Histórico append-only e à prova de adulteração do Runtime agêntico, com uma linha por Recorte, que liga o Recorte, o Sinal, o adaptador, o Relato, a regra aplicada e a decisão humana.
_Avoid_: registro, log de inferência, ledger

**Reexecução**:
Nova execução de um Relato a partir do Diário de inferências, com a mesma build, temperatura 0 e o mesmo número de threads, para auditar se o resultado se repete byte a byte.
_Avoid_: replay, reprodução

**Remessa**:
O que o Runtime agêntico envia ao SOC por Recorte: o Relato, as chamadas de ferramenta com o hash de cada resposta, a linha do Diário, os hashes do Recorte e do adaptador e a Proposta de contenção, quando houver. O Recorte completo fica na máquina.
_Avoid_: payload, telemetria, evento, log enviado

**Fila de confirmação**:
Lista no SOC com os Relatos não-Alerta, que o analista confirma em lote. Nenhum Relato fecha sem passar por ela ou por revisão humana.
_Avoid_: fechamento automático, auto-close, descarte

**Peso de custo**:
Número que o Runtime agêntico passa ao Guardião e que diz quanto pesa o custo de investigar frente ao custo de errar. Em produção, fica fixo na Liberação.
_Avoid_: orçamento, lambda, budget

**Proposta de contenção**:
Ação que o Runtime agêntico deriva de um Relato por regras determinísticas e versionadas. Só vale depois da aprovação humana.
_Avoid_: shield, upatch, recommended_shield

## Dados e liberação

**Contrato**:
Conjunto versionado de schema, prompt e versão do dataset que define a entrada e a saída do modelo. O v1 é a triagem do estudo de ablação. O v2 é o Relato do Guardião.
_Avoid_: formato, template

**Mutação**:
Variante de um Recorte real com o payload alterado. Herda o rótulo do original e nunca entra no teste.
_Avoid_: amostra sintética, dado gerado

**Exemplo sintético**:
Exemplo escrito do zero, sem log real por trás, como os do opensec-triage. Nunca entra no teste real.
_Avoid_: amostra sintética, dado gerado, golden set

**Família**:
Conjunto de Exemplos sintéticos gerados do mesmo perfil. É a unidade de aprovação dessa fonte: o responsável aprova a regra da Família e uma amostra das linhas.
_Avoid_: template, molde

**Teste real**:
Split de teste com Recortes reais da v12, a maioria de fontes novas. É onde o Guardião precisa superar o Rival.
_Avoid_: golden set, hold-out sintético

**Rival**:
O adaptador infosecn1nja/soc-triage-nemotron-bolt-e4b-lora, que o Guardião precisa superar no Teste real: Macro-F1 maior, FPR igual ou menor e não mais malicious perdidos.
_Avoid_: baseline (reservado ao Run 0), concorrente

**Ambiente de treino**:
Reprodução de data/raw que responde às Ferramentas de leitura durante o treino e a avaliação, só com eventos do mesmo grupo de incidente e até a hora da Âncora.
_Avoid_: SIEM simulado, sandbox, replay

**Carga no analista**:
Trabalho que o Guardião deixa para o SOC: Relatos que exigem decisão humana, a Fila de confirmação, falsos positivos que chegam ao analista e o material que ele precisa ler para decidir. É o resultado principal do estudo, medido com os malicious perdidos como restrição.
_Avoid_: fadiga de alertas (sintoma, não medida), workload, carga cognitiva (só com Estudo com analistas)

**Estudo com analistas**:
Experimento aprovado pelo CEP em que analistas de SOC triam Recortes com e sem Relato, para medir carga cognitiva, tempo e confiança indevida no Guardião.
_Avoid_: teste de usabilidade, avaliação humana

**Erro plantado**:
Relato errado de propósito, inserido no Estudo com analistas para medir se o analista o aceita sem conferir. Há Erros plantados nos dois sentidos: Alerta perdido e Falso positivo.
_Avoid_: pegadinha, caso armadilha

**Matriz de custo**:
Tabela pré-registrada com o custo de cada par de Veredito de referência e Veredito do Relato. Perder um malicious é o erro mais caro.
_Avoid_: pesos da recompensa

**Chamada desnecessária**:
Chamada de Ferramenta de leitura duplicada, inválida, fora da janela permitida ou além do mínimo de chamadas visto entre os Relatos corretos do mesmo Recorte.
_Avoid_: chamada redundante, desperdício

**Trajetória derivada**:
Exemplo de SFT montado a partir de um Recorte curado, em que as linhas de Contexto viram chamadas de Ferramentas de leitura executadas no Ambiente de treino.
_Avoid_: trajetória sintética, trajetória do professor

**Comparador**:
Sistema que o Guardião treinado por RL precisa superar com o mesmo custo de investigação, como o próprio Guardião sem ferramentas.
_Avoid_: baseline (reservado ao Run 0), linha de base

**Referência de fronteira**:
O modelo de nuvem mais capaz disponível para trabalho de defesa, rodado no Teste real como teto de qualidade. O Guardião não precisa vencê-lo: o estudo mede quanto da qualidade dele o Guardião alcança, a que custo por alerta e com quanto dado saindo da máquina.
_Avoid_: baseline, Rival, Comparador, teto

**Suíte adversarial**:
Conjunto de avaliação separado dos splits, com injeções de prompt no Registro de Recortes reais, em moldes que o treino não contém. Mede injeções que rebaixam e que inflam Alertas. É um teste de regressão, não uma prova de robustez.
_Avoid_: teste de injeção, red team

**Liberação**:
Aprovação escrita do responsável pelo estudo para um adaptador, vinculada aos hashes do adaptador, dos dados e da configuração e selada por uma assinatura que o Runtime agêntico verifica ao carregar o adaptador.
_Avoid_: deploy, publicação
