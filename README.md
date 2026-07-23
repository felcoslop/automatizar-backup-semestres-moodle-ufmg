# automatizar-backup-semestres-moodle-ufmg

Ferramenta de linha de comando para baixar e organizar todo o material das
disciplinas do Moodle da UFMG (`virtual.ufmg.br`, portal "Minhas Turmas"),
de todos os semestres, e montar um vault do Obsidian a partir do resultado.

O login é feito por voce, manualmente, num navegador real controlado pela
ferramenta. A sessao fica salva e e reaproveitada nas execucoes seguintes.

## O que ele faz

- Le o portal "Minhas Turmas" e lista todas as turmas de todos os semestres.
- Entra em cada disciplina e percorre todas as secoes, abas e blocos (inclusive
  formatos em seccoes/onetopic/tiles).
- Baixa e organiza em `Acervo_UFMG/<semestre>/<materia>/...`:
  - arquivos soltos (`mod/resource`): PDFs, slides, docs, etc.;
  - pastas (`mod/folder`): cada arquivo, preservando as subpastas;
  - tarefas (`mod/assign`): enunciado, os arquivos que voce enviou e o feedback;
  - links (`mod/url`): salvos como atalho `.url` e num indice `links.csv`;
  - videos do YouTube: baixados em ate 720p (inclui playlists);
  - Google Drive: arquivos e pastas publicos.
- Unifica turmas da mesma materia no mesmo semestre (metaturma + turma) numa
  pasta so, com o codigo da turma em subpastas.
- Gera um vault do Obsidian com notas de indice navegaveis apontando para os
  arquivos.

## Requisitos

- Python 3.12 ou superior
- Node.js (usado pelo yt-dlp para resolver o desafio JavaScript do YouTube)
- ffmpeg no PATH (usado para juntar video e audio dos downloads do YouTube)

## Instalacao

```
pip install -r requirements.txt
python -m playwright install chromium
```

Garanta que `ffmpeg` e `node` estejam acessiveis no PATH.

## Uso

O script principal e o `moodle_grab.py`. Ele aceita um modo como argumento:

```
python moodle_grab.py catalog     # mapeia os cursos e salva catalogo.json
python moodle_grab.py download    # baixa arquivos, tarefas e links; ao final, videos
python moodle_grab.py all         # catalog + download em sequencia
python moodle_grab.py retry       # refaz apenas o que falhou (le _falhas.json)
python moodle_grab.py patch       # reprocessa apenas cursos que ficaram com 0 itens
python moodle_grab.py drive       # baixa apenas os links do Google Drive (le links.csv)
python moodle_grab.py videos      # baixa/retoma apenas os videos do YouTube (le links.csv)
python moodle_grab.py ytlogin     # abre o YouTube no navegador para exportar cookies
python moodle_grab.py inspect     # diagnostico: salva o HTML renderizado de um curso
```

Fluxo tipico:

```
python moodle_grab.py catalog
python moodle_grab.py download
python moodle_grab.py retry        # se sobrou alguma falha
python moodle_grab.py drive        # arquivos do Google Drive
python build_obsidian.py           # monta o vault do Obsidian
```

Ao iniciar, o navegador abre no portal. Faca o login (usuario, senha e 2FA se
houver), espere a pagina "Minhas Turmas" carregar e pressione ENTER no terminal.

### Videos do YouTube

Para baixar videos, o YouTube exige cookies validos. Rode uma vez:

```
python moodle_grab.py ytlogin
```

Isso abre o YouTube no navegador para voce logar na sua conta Google; ao
pressionar ENTER, os cookies sao exportados para `youtube_cookies.txt`. Depois:

```
python moodle_grab.py videos
```

Os videos vao para uma subpasta `_videos` dentro da pasta de cada materia.
Playlists sao baixadas por completo, cada uma em sua propria subpasta.

## Estrutura de saida

```
Acervo_UFMG/
  <semestre>/                      # ex.: 2025_2, 2026_1
    <materia>/
      <turma>/                     # quando ha metaturma + turma
        arquivo.pdf
        _meu_envio/                # arquivos enviados nas tarefas
        _enunciado/
        _feedback/
        _videos/                   # videos do YouTube
      materia_link.url             # links externos
  links.csv                        # indice de todos os links externos
  catalogo.json                    # mapa dos cursos e modulos
```

## Vault do Obsidian

```
python build_obsidian.py
```

Percorre a pasta `Acervo_UFMG` e cria uma nota `_indice.md` em cada pasta,
formando a navegacao Inicio -> Semestre -> Materia -> arquivos, com links para
PDFs, videos, codigos, imagens, envios e links externos. Abra `Acervo_UFMG`
como vault no Obsidian e abra a nota `_indice.md` na raiz.

## Notas de funcionamento

- Retomavel: arquivos ja baixados sao registrados em `_baixados_urls.json` e
  nao sao rebaixados; videos usam um arquivo de historico proprio por pasta.
- Falhas sao registradas em `_falhas.json` e podem ser refeitas com o modo
  `retry`. Erros ficam em `erros.log`.
- Re-login automatico: se a sessao expirar durante a execucao, o script tenta
  clicar em "Entrar" novamente (as credenciais ja ficam preenchidas pelo
  perfil salvo); so pede acao manual se isso nao bastar.
- As varias variaveis de configuracao ficam no topo do `moodle_grab.py`
  (limite de resolucao dos videos, semestres a excluir, download de playlists,
  navegador de cookies, entre outras).

## Arquivos do projeto

- `moodle_grab.py`: coletor e baixador principal.
- `build_obsidian.py`: gerador do vault do Obsidian.
- `requirements.txt`: dependencias Python.
