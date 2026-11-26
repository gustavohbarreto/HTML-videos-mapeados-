# Página institucional do Video Reconstruction Studio

Site institucional estático em português. A demonstração usa três quadros de um vídeo público. O site não precisa de backend, dependências, chaves ou variáveis de ambiente. As imagens, a fonte e os scripts são servidos pela própria página.

## Prévia local

Execute na raiz do repositório:

```sh
python3 -m http.server 4173 --directory landing-page --bind 127.0.0.1
```

Abra `http://127.0.0.1:4173`. A interface apresenta o propósito do projeto e a integração oficial com o ChatGPT como pendente de aprovação.

## Publicar via GitHub e Cloudflare Pages

A página deve estar presente na branch de produção do repositório `gustavohbarreto/HTML-videos-mapeados-`. No painel Cloudflare, crie um projeto **Pages** com integração Git e selecione esse repositório. Autorize o acesso somente ao repositório necessário.

| Campo | Valor |
| --- | --- |
| Production branch | `main`, ou a branch escolhida que já contém a pasta |
| Framework preset | `None` |
| Root directory | Deixe em branco para usar a raiz do repositório |
| Build command | Deixe em branco |
| Build output directory | `landing-page` |
| Environment variables | Nenhuma |

Apenas o diretório de saída deve ser disponibilizado pelo Pages. Depois do deploy, abra a URL de produção atribuída pelo Cloudflare, confira a página e use essa URL como apresentação do projeto no formulário oficial.

- [Configuração de build no Cloudflare Pages](https://developers.cloudflare.com/pages/configuration/build-configuration/)
- [Integração do Cloudflare Pages com Git](https://developers.cloudflare.com/pages/configuration/git-integration/)
- [Formulário de interesse no Sign in with ChatGPT](https://openai.com/form/sign-in-with-chatgpt-interest/)

## Mídia e tipografia

- Os três WebPs são os quadros de índices 15, 60 e 120, extraídos em 960 × 540 pelo FFmpeg a partir do vídeo CC0 publicado nos exemplos da MDN. [Vídeo fonte](https://github.com/mdn/interactive-examples/blob/main/live-examples/media/cc0-videos/flower.mp4) · [Licença do repositório](https://github.com/mdn/interactive-examples/blob/main/LICENSE)
- A página usa Bricolage Grotesque em um subconjunto WOFF servido localmente, com a licença SIL Open Font License incluída em `assets/OFL-Bricolage-Grotesque.txt`. [Fonte e licença](https://github.com/google/fonts/tree/main/ofl/bricolagegrotesque)
