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

O comando gera oito poses por combinação de movimento e direção. Os quatro ciclos de locomoção ocorrem no lugar e mantêm a orientação do sprite. As direções de strafe são relativas ao personagem. A ação de apagar fogo tem início, jato e retorno à postura neutra, com reprodução única no GIF.

- `sheets/` guarda as folhas geradas e os prompts.
- `out/` guarda os GIFs transparentes, as tiras PNG RGBA e o `character.json` usado pelo exportador do SpriteCast.

Rode `pack` no lugar de `all` para recortar as folhas existentes novamente. Use `--action` e `--facing` para limitar o processamento, ou `--again` para substituir as folhas selecionadas. A geração retoma a partir das folhas que ainda faltam. `--workers` controla quantas sessões do CLI rodam simultaneamente.
