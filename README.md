# Video Reconstruction Studio

Aplicação local para analisar uma gravação, extrair referências PNG e preparar prompts de reconstrução para geradores externos. Mantida no repositório existente de [gustavohbarreto](https://github.com/gustavohbarreto/HTML-videos-mapeados-).

## Iniciar no macOS

### Dependências

- Terminal nativo Apple Silicon. `uname -m` deve mostrar `arm64`.
- Git. Se o macOS pedir as ferramentas de linha de comando, instale com `xcode-select --install`.
- Homebrew para Apple Silicon em `/opt/homebrew`. Se ainda não estiver instalado, siga as instruções oficiais. [Homebrew](https://brew.sh/)
- Python 3.12 e FFmpeg com FFprobe. O ambiente virtual instala NumPy (`>=1.26,<3`) e Pillow (`>=10.4,<13`) de `requirements.txt`.

### Instalação e primeira execução

No Terminal, fora de um checkout existente:

```bash
eval "$(/opt/homebrew/bin/brew shellenv)"
brew install python@3.12 ffmpeg
git clone https://github.com/gustavohbarreto/HTML-videos-mapeados-.git
cd HTML-videos-mapeados-
"$(brew --prefix python@3.12)/bin/python3.12" -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
.venv/bin/python -c 'import platform; print(platform.machine())'
ffprobe -version
./start.sh --open
```

O Python deve indicar `arm64`. O Studio tenta abrir o navegador em `http://127.0.0.1:3000`. Se a abertura automática falhar, acesse o endereço e use o código no arquivo privado `~/.local/share/video-reconstruction-studio/access-code`. No Finder, use **Ir → Ir para a pasta** para abrir o diretório de dados e localizar o arquivo. Encerre com **Ctrl+C**. Para abrir novamente, entre no checkout e execute `./start.sh --open`.

Se a porta 3000 estiver ocupada, execute `./start.sh --open --port 3100` e use `http://127.0.0.1:3100`. O parâmetro `--data-dir` permite escolher outro diretório privado. Em Linux, instale Python, o suporte a `venv`, FFmpeg e FFprobe pelo gerenciador de pacotes e use `python3 -m venv .venv`.

## Fluxo de trabalho

1. Envie um vídeo, descreva as alterações desejadas e, se necessário, envie a imagem oficial do personagem e referências complementares para os elementos a substituir. O Studio aceita MP4, MOV, WebM, MKV e outros contêineres habilitados pelo analisador. Os limites são 512 MiB, 10 minutos, 90.000 quadros e 16 megapixels por imagem.
2. Escolha **Analisar vídeo**. O Studio mede a sequência decodificada, seleciona o primeiro e o último quadro reais e escolhe o quadro intermediário pela relevância visual estimada. A grade reúne até 12 quadros em ordem cronológica.
3. Baixe as referências e a grade. A **Linha do tempo** abre qualquer quadro por índice e permite selecionar uma referência principal ou uma posição na grade. Uma alteração marca os prompts dependentes para regeneração.
4. Copie os três prompts de imagem para o gerador que escolher. Em cada edição, anexe o quadro PNG como imagem 01 e a referência oficial do personagem como imagem 02. Para a geração de vídeo, anexe as três imagens aprovadas e a grade na ordem indicada no Studio.
5. Use **Melhorias e Correções** para escolher alvos, registrar observações e comparar um resultado. O Studio conserva o histórico de versões de cada prompt. Propostas de regras ficam pendentes até decisão explícita. As aprovadas em **Incorporar à skill** passam a valer para futuras gerações.

A duração do contêiner e o timestamp do último quadro aparecem separadamente. O Studio usa os PTS da faixa para CFR e VFR, com timestamps relativos ao primeiro quadro apresentado. As medições locais incluem luma, contraste, diferença entre quadros, registro bidimensional estimado, candidatos a cortes e níveis de áudio. Diferenças entre vídeo e resultado são calculadas nos tempos mais próximos das referências principais. A avaliação semântica de pose, piscadas, objetos, oclusão, água, vento e identidade depende de inspeção visual. A seleção de movimento local usa sinais de imagem como aproximação. A contagem de tomadas é heurística.

Informações do FFprobe são diferenciadas de medições e estimativas. O processamento analítico examina os quadros em escala reduzida para limitar memória. Os PNGs são extraídos sob demanda com a resolução original após orientação, e as miniaturas da interface são geradas separadamente. A grade redimensiona as imagens proporcionalmente e põe a identificação fora da fotografia. A interface mostra quadros extraídos pelo FFmpeg como imagens de análise. Referências enviadas e materiais de comparação ficam disponíveis como arquivos de entrada. A criação de imagens e vídeos acontece na ferramenta externa escolhida pelo usuário. Prévia em navegador usa a mídia original e tenta MP4 local quando o formato combina com o FFmpeg, mas o navegador não o reproduz diretamente.

## Evidências e qualidade da análise

A análise técnica decodifica a sequência em escala reduzida, mede luma em nove regiões do quadro, nitidez relativa por bordas, variação entre quadros e deslocamento aparente do conteúdo. O deslocamento só é registrado quando há correspondência suficiente. Esses sinais sustentam candidatos de exposição, atividade e corte. A descrição de ações, personagens, oclusões, objetos e causas físicas exige evidência visual revisada.

O intermediário é uma sugestão até receber confirmação. A pontuação considera diferenças dos estados de abertura e fechamento, atividade acumulada em uma janela curta, nitidez relativa e posição temporal. A grade preserva as três referências e favorece lacunas temporais, diversidade e atividade. Use **Recalcular seleção** para reaproveitar medições existentes ou **Refazer medições** para obter também as novas medições regionais. As duas operações preservam o histórico. As referências previamente confirmadas pelo usuário são mantidas. Gere novamente os prompts que a interface marcar como desatualizados.

Em **Linha do tempo e evidências**, baixe amostras de até 24 quadros de um intervalo, com manifesto de índices e timestamps medidos. A amostra reduz os quadros maiores para no máximo 960 pixels na maior dimensão e usa um diretório temporário apagado ao terminar. Os downloads das referências principais continuam na resolução original. A amostra é calculada sob demanda e o servidor limita a concorrência.

Use **Registrar evento** para documentar observações, ou importe o objeto `semantic` da resposta em **Revisar externamente**. A revisão pode enviar `events`, `continuity`, `frame_observations`, `sample_requests` e uma `peak_recommendation`. Cada evento identifica um elemento, um intervalo de frames, evidências e confiança. A continuidade registra visibilidade e oclusão independentemente dos demais movimentos. Os timestamps são derivados dos frames, e sugestões de troca intermediária só são aplicadas por confirmação. Quando a revisão altera evidências, somente os prompts que dependem delas ficam desatualizados. Cada versão mantém o texto integral, referências de evidência, verificações técnicas e a associação com seções relevantes da skill.

Em **Melhorias e Correções**, a comparação coloca o quadro de referência, a imagem do personagem e o material informado no mesmo cartão. Revisões pontuais mantêm o conteúdo já revisado quando suas referências continuam válidas. Aprovações de regras permanecem explícitas.

## Consistência fotográfica

O protocolo fotométrico foi aprovado como revisão permanente da skill. Na primeira abertura da skill, o Studio adiciona uma versão com as regras atuais e os três bloqueios fotométricos. O original e as versões anteriores ficam preservados. Restaurar uma versão antiga das regras do espaço de trabalho mantém o protocolo obrigatório ativo. Os prompts antigos são marcados para regeneração sem recalcular quadros ou substituir seu histórico.

1. Em **Consistência fotográfica → Editar contexto**, registre em inglês as características intrínsecas verificadas na imagem oficial e as condições compartilhadas de câmera e iluminação observadas no vídeo.
2. Em **Registrar região**, escolha um dos três quadros, uma área e o estado da observação. Para uma medição direta opcional, informe x, y, largura e altura em frações de 0 a 1 a partir do canto superior esquerdo. O Studio calcula luma codificada e dispersão nos pixels do retângulo. Direção física de luz e pigmentação precisam de inspeção visual.
3. Em uma referência complementar ou comparação de imagem, use **Aprovar para continuidade**. Essa imagem complementa a identidade e as cores intrínsecas. O frame original de cada instante permanece a referência para pose, enquadramento e iluminação. O cartão de cada prompt informa o número de cada anexo. Se trocar a referência oficial, revalide as imagens de continuidade para a nova identidade.
4. Gere os prompts afetados novamente. A revisão externa inclui o contexto, a hierarquia e os protocolos da skill. O JSON retornado pode registrar `photometry.shared` e `photometry.regions`. As medições declaradas no JSON são substituídas por medições locais do retângulo, quando informado.

A validação estrutural garante a inclusão dos protocolos e os vínculos de referência. Para validar a consistência cromática, compare as três imagens produzidas externamente, observando pigmentação, assimetria de luz, sombras adaptadas à anatomia e o fundo preservado.

## ChatGPT e revisão visual

O Studio funciona localmente com análise computacional e prompts em inglês montados com os dados verificados. Para o site público, a documentação oficial do **Sign in with ChatGPT** descreve dois acessos:

| Capacidade | Requisito para o Studio |
| --- | --- |
| Identidade no site | A prévia está disponível para parceiros selecionados. A OpenAI precisa provisionar o cliente, cadastrar a URL exata de callback e informar o método de autenticação na troca de código. O fluxo usa OpenID Connect e OAuth 2.0 Authorization Code com PKCE. Os escopos `openid profile email` fornecem identidade. |
| Inferência pelo plano ChatGPT | A OpenAI precisa aprovar o uso do plano para o app hospedado, e cada usuário precisa conceder a permissão. Usuários Plus e Pro elegíveis podem usar a assinatura ou créditos disponíveis em apps participantes. O Plus, por si só, não habilita o Studio a enviar pedidos de inferência. |

A etapa externa é o [formulário oficial de interesse](https://openai.com/form/sign-in-with-chatgpt-interest/). A solicitação deve descrever o Studio como site público multiusuário para analisar quadros reais e elaborar prompts. Solicite acesso de identidade e de uso do plano para inferência visual. Após a aprovação, confirme os escopos concedidos, os modelos com visão, as cotas e as condições de uso sem cobrança adicional antes de habilitar requisições.

A prévia documentada para apps locais e open source tem registro e autorização próprios. Nessa modalidade, a Responses API aceita imagens conforme o modelo e requer `store: false` e `stream: true`. Esses detalhes orientam o preparo dos lotes. O contrato de inferência do site hospedado precisa ser confirmado no provisionamento de parceiro.

O backend hospedado deverá guardar transações de autorização de uso único, validar assinatura do ID token, emissor, audiência, expiração e nonce, além de proteger a associação com o espaço de trabalho autenticado. A autorização de inferência permanece separada da sessão e dos privilégios administrativos do Studio. O backend manterá as credenciais de processamento por usuário e tratará revogação sem expor tokens no navegador. A skill integral, o contexto do projeto, as correções e o manifesto dos lotes já ficam disponíveis no fluxo de revisão.

Pelo botão **Revisar externamente**, copie o pacote de revisão para uma conversa na conta ChatGPT que você escolher. O pacote inclui a skill original completa, os dados técnicos, a cronologia, as referências, as regras ativas, os prompts atuais e as últimas quatro correções disponíveis. **Baixar lotes de revisão** exporta JPEGs dos quadros principais e da grade em ordem cronológica, até cinco por lote e 15 no total. Descompacte o ZIP e anexe as imagens escolhidas. O manifesto registra os timestamps, as âncoras e a cobertura da amostra. O ZIP fica limitado aos quadros do vídeo fonte. A grade PNG e os downloads originais continuam disponíveis. Cole a resposta JSON no Studio para importar versões dos alvos escolhidos. O Studio verifica a revisão dos prompts, referências e versão da skill, além dos parâmetros técnicos do prompt mestre, antes de aceitar a importação. Revise o texto recebido antes de usar os prompts em um gerador.

O aplicativo não faz requisições externas, mantém credenciais de IA fora do sistema e não depende de uma conta ChatGPT ou desta conversa. Para trocar de conta no fluxo manual, faça o login no ChatGPT de sua preferência. Use apenas os serviços e condições que você tiver autorizado.

- [Integração oficial para sites públicos](https://developers.openai.com/siwc/website)
- [Solicitação de acesso de parceiro](https://developers.openai.com/siwc/request-client-id)
- [Guia rápido oficial de Sign in with ChatGPT](https://developers.openai.com/siwc/quickstart)
- [OpenAI Cookbook sobre Sign in with ChatGPT](https://developers.openai.com/cookbook/articles/sign-in-with-chatgpt)
- [Limitações da prévia para projetos open source](https://developers.openai.com/siwc/token-sharing-open-source/preview-limitations)

## Apple Silicon M1 com 8 GB

Use Terminal, Homebrew, Python e FFmpeg nativos ARM64. Confirme a arquitetura com `uname -m` e `python3 -c 'import platform; print(platform.machine())'`. As duas saídas devem indicar `arm64`. Para importar gravações grandes, comece com 1080p e mantenha espaço em disco para o original, os PNGs, a grade e a prévia do navegador.

O Studio processa uma análise por vez. O cálculo usa quadros de 96 × 54 em sequência e o FFmpeg é configurado com dois threads nos caminhos de extração. Os lotes reaproveitam as miniaturas com dimensões máximas de 640 × 480, sem ampliar quadros menores, e são gravados em um ZIP temporário no diretório privado de dados. O consumo de memória em um M1 de 8 GB ainda precisa ser medido. Os testes de regressão foram executados em Linux.

## Atualizar uma instalação existente

Encerre o Studio com **Ctrl+C** e execute no checkout que já usa:

```bash
git switch main
git pull --ff-only origin main
.venv/bin/python -m pip install -r requirements.txt
./start.sh --open
```

Os dados existentes permanecem no diretório configurado. Abra o projeto anterior e escolha **Refazer medições** para preservar seu histórico e obter a análise nova. Se o Safari mostrar a tela inicial sem abrir a interface, confirme o endereço local indicado no Terminal, recarregue a página e verifique se JavaScript está ativo. O cartão de acesso permanece visível se o script falhar. Há uma validação automatizada para armazenamento local negado no Chromium. A reprodução e a primeira abertura no Safari do macOS requerem validação no aparelho.

## Projetos, skill e controle administrativo

O repositório é mantido na conta `gustavohbarreto`. O administrador controla o usuário do sistema operacional, os arquivos da instalação e as permissões do diretório de dados. O código da instalação pessoal continua compatível com projetos existentes. Contas convidadas usam espaços separados para projetos, mídias, históricos e regras aprovadas. A identidade Git, os privilégios administrativos, a sessão do Studio e a futura autorização ChatGPT são independentes.

O responsável pela instalação pode criar um espaço de trabalho local por convite. Use um caminho privado fora do checkout para o arquivo com o código:

```bash
.venv/bin/python -m studio.accounts \
  --data-dir ~/.local/share/video-reconstruction-studio \
  --output ~/usuario.studio-invite
```

O código entra no formulário do Studio. A aplicação guarda o hash do convite, mantém as sessões no servidor e usa um cookie HttpOnly. Para substituir o código e invalidar as sessões daquele usuário, repita o comando com `--rotate ID_DO_ESPAÇO` e indique um novo arquivo de saída. O código antigo deixa de funcionar. A ação de revogar sessões na interface afeta somente o espaço autenticado. Alterar o código da instalação pessoal preserva os espaços convidados.

Os dados ficam por padrão em `~/.local/share/video-reconstruction-studio`. Use um diretório de sua propriedade com permissões privadas (`700`). O Studio protege os projetos com uma sessão local. O código inicia no arquivo privado `access-code` e é trocado a cada início. Para encerrar todas as sessões e rotacionar o código durante a execução, abra **Configurações → Revogar sessões locais**. Quem controla a instalação decide com quem compartilha o código. O diretório contém mídias, quadros, medições, histórico e regras. Mantenha-o fora do checkout. Use **Projetos** para abrir, renomear, duplicar e excluir projetos. O servidor utiliza uma trava por diretório de dados. Feche o Studio antes de fazer cópias do diretório completo ou transferi-lo para outra instalação. Use um diretório privado para backups.

A skill [Video Reconstruction Master](skills/video-reconstruction-master/SKILL.md) é preservada integralmente. Na interface **Skill**, é possível consultar e copiar o original, editar ou desativar regras adicionais, comparar versões, importar ou copiar a configuração das regras e restaurar uma versão anterior. A restauração cria uma nova versão e preserva o histórico. Regras específicas de um projeto permanecem nesse projeto. Um aprendizado aprovado é uma instrução persistente, sem treinamento do modelo.

Para modificar a aplicação, edite o checkout com o editor de sua escolha. Para atualizar, faça uma cópia privada dos dados, atualize o checkout autorizado e execute novamente a instalação de dependências. O proprietário pode transferir a instalação e tocar a manutenção com Git e ferramentas locais. Antes de publicar o código, confira a autoria que ficará visível no GitHub e mantenha dados privados inteiramente fora dos arquivos que serão publicados.

## Requisitos para disponibilização pública

O servidor atual escuta em loopback. Os convites permitem validar o isolamento na instalação local. Antes de expor um serviço público:

- Defina hospedagem, origem HTTPS e configuração de proxy. Use sessões próprias do Studio com cookies Secure e controles de origem, expiração, recuperação e revogação. Proteja a gestão de usuários e o acesso administrativo.
- Aplique limites por usuário de armazenamento, uploads, requisições e trabalhos pendentes. Isole FFmpeg e downloads em uma fila de processamento com limites de CPU, RAM e tempo. Teste uploads concorrentes de arquivos grandes.
- Preserve a autorização por espaço em armazenamento, filas, resultados, backups e operações de suporte. Defina retenção, exclusão de vídeos e informações de privacidade. Configure monitoramento com credenciais e dados pessoais expurgados dos registros.
- Confirme com a OpenAI a modalidade para web pública, aprovação, permissões, escopos, revogação e direitos de inferência da assinatura. Valide autenticação e análise de ponta a ponta com duas contas autorizadas. Mantenha o assistente de revisão manual disponível durante essa validação.
- Faça validação de segurança e de carga antes de abrir o cadastro. A disponibilidade pública depende dessas verificações e das decisões de hospedagem.

## Estrutura

| Caminho | Responsabilidade |
| --- | --- |
| `web/` | Interface HTML, CSS e JavaScript |
| `studio/server.py` | HTTP local, validação da origem, sessão, e entrega de arquivos por espaço |
| `studio/accounts.py` | Convites locais, expiração e revogação de sessões |
| `studio/media.py` | FFmpeg, FFprobe, sinais audiovisuais, quadros e grade |
| `studio/projects.py` | Processamento cancelável, revisão, comparação e projetos |
| `studio/prompts.py` | Prompts, versões, revisões e pacote externo |
| `studio/visual.py` | Manifestos, lotes de revisão e amostras densas por intervalo |
| `studio/selection.py` | Candidatos intermediários e grade com cobertura temporal |
| `studio/evidence.py` | Validação de eventos, continuidade, evidências e intervalos |
| `studio/storage.py` | Persistência e histórico versionado da skill |
| `tests/` | Testes locais de API, mídia e navegador |

O servidor usa a biblioteca padrão do Python, NumPy e Pillow. Os resultados são escritos de forma atômica. FFmpeg lê somente arquivos locais e usa uma lista de contêineres habilitados. As telas usam dados de mídia como conteúdo, sem executá-los como código ou sobrescrever a skill. Quando as medições já foram salvas, uma nova tentativa reaproveita esse ponto de retomada.

## Testes

```bash
.venv/bin/python -m unittest discover -s tests -p 'test_studio.py'
```

Para incluir o navegador:

```bash
.venv/bin/python -m pip install playwright
.venv/bin/python -m playwright install chromium
.venv/bin/python -m unittest discover -s tests
```

Use `STUDIO_CHROMIUM` para selecionar um Chromium já instalado. Os testes criam mídias sintéticas temporárias e validam isolamento entre espaços, rotação de convites, extração, downloads, timestamps, cancelamento, retomada, comparações, revisões seletivas, regras, histórico, reprodução e clipboard. O teste de importação externa usa uma resposta local de teste e valida o contrato de importação. A integração autenticada com ChatGPT não é exercitada.
