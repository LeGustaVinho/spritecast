# SpriteCast com Codex CLI

Abra um terminal na raiz do repositório. Use uma versão do Codex CLI com geração nativa de imagens e faça login na sua conta do ChatGPT.

```powershell
codex login status
# Se precisar entrar na conta:
codex login
python -m pip install "Pillow>=10"
```

O SpriteCast envia os PNGs de referência e o prompt diretamente para `codex exec`. Se o executável estiver fora do `PATH`, defina `SPRITECAST_CODEX` com o caminho dele. Os fluxos que renderizam guias 3D também usam as dependências verificadas por `python skills/spritecast/scripts/doctor.py --fix`.

## Human-1 em quatro direções

Coloque `N.png`, `E.png`, `S.png` e `W.png` numa única pasta. Os quatro PNGs devem ter transparência e a mesma dimensão de tela. Cada folha usa a referência da sua direção.

```powershell
python skills/spritecast/scripts/referenceclips.py all work/human-1/references work/human-1 --description "Human-1, an armored space crew member with off-white plates, charcoal joints and turquoise status lights" --height 1.8
```

A câmera é a do jogo: oblíqua a 45°, com o chão e a altura na mesma escala, 96 px por metro (`--ppm`). O prompt pede essa vista ao Codex mesmo que a referência tenha outro ângulo; as referências dão o desenho e a direção do personagem, não a câmera. No `pack`, a figura parada fica com `--height` metros na tela (da sola ao topo da cabeça ou do que ela veste; 1,8 por padrão) na tela das referências, com os pés onde estão os delas. O `character.json` grava `camera` e `height_m`; tiras empacotadas com outra câmera ou escala não se misturam a ele.

O comando gera seis quadros para `idle` e oito para cada caminhada e para a ação de apagar fogo. Selecione `--action run` para gerar uma corrida de 16 quadros ou `--action run-backward`, `--action run-strafe-left` e `--action run-strafe-right` para corridas de oito quadros. Os ciclos de locomoção ocorrem no lugar e mantêm a orientação do sprite. As direções de strafe são relativas ao personagem. A ação de apagar fogo tem início, jato e retorno à postura neutra, com reprodução única no GIF.

- `sheets/` guarda as folhas geradas e os prompts.
- `out/` guarda os GIFs transparentes, as tiras PNG RGBA e o `character.json` usado pelo exportador do SpriteCast.

Para revisar antes de exportar, execute `draw` com `--action` e `--facing`, confira a folha e execute `pack` com a mesma seleção. Use `--again --note "correção"` para redesenhar a folha com o resultado da revisão. Use um diretório de saída novo ao trocar a grade de inatividade antiga de oito quadros para a nova de seis. A geração retoma a partir das folhas que ainda faltam. `--workers` controla quantas sessões do CLI rodam simultaneamente.

Ao desenhar um único movimento humanoide em uma direção, você pode passar um guia adicional com `--pose-guide caminho.png`. Organize as poses na mesma grade da folha de saída e indique o braço esquerdo em azul, o direito em vermelho, a perna esquerda em verde e a direita em amarelo. O guia determina as fases da passada. A referência da direção continua determinando a aparência do personagem.

As folhas solicitam transparência nativa. Se a folha gerada apresentar um fundo opaco, use `--matte --again` para redesenhar sobre uma cor removível. O empacotamento gera a tira PNG e a prévia GIF com transparência.

## Validação automática de QA (`validate.py`)

O `pack` do `referenceclips.py` (assim como `charpipe.py`, `creature.py` e `pixelart.py`) executa automaticamente **14 validações determinísticas** (11 **P0**: deriva de posição, pivô, identidade, escala, proporções, erros de anatomia, incoerência temporal, loop quebrado, desalinhamento de frames, corte do sprite e frames ausentes/duplicados; 3 **P1**: deslizamento de pé, contato com o chão e tremor), exibe um resumo no terminal e grava `out/qa-report.json` sem bloquear por padrão. Use `--strict` para falhar com código de saída `1` quando houver P0 bloqueantes.

Para auditar uma pasta de saída ou tira PNG avulsa sob demanda:

```powershell
python skills/spritecast/scripts/validate.py work/human-1/out --write
python skills/spritecast/scripts/validate.py work/human-1/out --strict --only walk,run --facing E,W
python skills/spritecast/scripts/validate.py work/human-1/out/walk-E.png --frames 8 --type walk --reference work/human-1/references/E.png
```
