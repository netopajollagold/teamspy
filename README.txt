RADAR FUTEBOL V2 — WEB + MODO TV

O painel público (/) e o modo TV (/tv) consultam o mesmo servidor e o mesmo banco. A administração permite cadastrar/remover equipes e atualizar a coleta mediante chave. As leituras individuais ficam no navegador. A coleta RSS roda a cada 120 segundos após terminar a consulta; os navegadores atualizam a cada 10 segundos. O modo TV troca páginas de até 6 manchetes a cada 20 segundos. Usa Google Notícias RSS (não integra diretamente cada portal); atraso de indexação e indisponibilidade são possíveis.

TESTAR NO WINDOWS
1. Extraia os arquivos e instale Python 3 se necessário.
2. Abra INICIAR_LOCAL.bat e defina uma chave de administração para a sessão.
3. Abra http://127.0.0.1:8765 e clique em Administração. Para TV, abra /tv.

PUBLICAR NA INTERNET (Railway, por exemplo)
1. Envie os arquivos extraídos para um repositório GitHub (privado ou público; NÃO inclua a chave nem radar.db).
2. No Railway, crie um projeto com Deploy from GitHub repo e selecione o repositório. O Dockerfile é detectado.
3. Em Variables configure RADAR_ADMIN_KEY com uma chave longa e aleatória (32 ou mais caracteres). Configure HOST=0.0.0.0, RADAR_DB=/data/radar.db, PORT=8080.
4. Adicione um volume persistente montado em /data ao serviço. Use uma única instância; o banco é SQLite e a coleta ocorre no mesmo processo. Configure o healthcheck /health se disponível. Escolha um plano que permita funcionamento contínuo, com sono/desligamento automático desativado.
5. Gere o domínio público HTTPS em Networking (porta 8080). A URL criada pelo provedor é o painel; acrescente /tv para a televisão. Não há URL pública antes desse procedimento.
6. Valide os status das fontes, o cadastro e persistência após um reinício e o modo TV no navegador real do aparelho.

SEGURANÇA E LIMITAÇÕES
Qualquer pessoa com a URL pública pode ler as manchetes e a lista de equipes; só a chave de administração permite alterações. Nunca compartilhe essa chave com os visitantes. Use HTTPS e não exponha informações internas confidenciais. Não há autenticação por usuário ou bloqueio de visualização nesta versão. A hospedagem pode ter custo; serviços grátis podem dormir e não oferecer persistência. Se a TV não suportar seu navegador ou tela cheia, utilize um computador conectado por HDMI. O monitoramento não garante cobertura integral nem publicação instantânea. Sem API paga para notícias.
