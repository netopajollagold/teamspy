RADAR FUTEBOL — V2.1 / RENDER GRATUITO PARA TESTES

1. Extraia o ZIP. Crie um repositório no GitHub (https://github.com/new). Pode ser privado.
2. No repositório, envie todos os arquivos extraídos para a raiz, sem enviar o ZIP. Confirme que app.py, Dockerfile, index.html, tv.html e render.yaml aparecem na raiz. Não envie arquivos .db ou senhas.
3. Entre em https://dashboard.render.com/ com sua conta, conecte o GitHub e escolha New > Blueprint. Selecione o repositório criado. O render.yaml define um único Web Service Docker no plano Free. Confira que o custo mensal mostrado é zero antes de confirmar. Não adicione discos nem recursos pagos.
4. Após o deploy bem-sucedido, abra o Web Service radar-futebol. Em Environment, visualize RADAR_ADMIN_KEY, gerada automaticamente pelo Render. Guarde a chave em local seguro; nunca a compartilhe com visitantes nem a envie no chat.
5. Copie o domínio HTTPS que aparece no painel. A raiz / é o portal público; /tv é o modo televisão; /health é o teste técnico. No portal, clique Administração e informe a chave. Cadastre as equipes que deseja acompanhar. Não existe endereço público confirmado antes do deploy.
6. Abra /tv no navegador da TV (ou em um computador conectado via HDMI). Ative tela cheia se suportado. Outros integrantes podem abrir o portal simultaneamente. A TV consulta o servidor a cada 10 segundos; a busca de notícias roda aproximadamente a cada 2 minutos enquanto o servidor estiver ativo.

LIMITES DO TESTE
- A hospedagem gratuita pode suspender o serviço após 15 minutos sem tráfego de entrada e pode reiniciá-lo a qualquer momento. Enquanto a TV estiver ativa e fazendo consultas, há tráfego normal; não é garantia de funcionamento contínuo.
- O banco SQLite está em /tmp: equipes cadastradas e histórico podem desaparecer após suspensão, reinício ou nova publicação. Mantenha uma lista das equipes para recadastrar. A versão gratuita não possui disco persistente. O Render oferece Postgres gratuito temporário, mas esta versão não está integrada a ele.
- O plano gratuito tem limites de horas e tráfego. Consulte https://render.com/docs/free e acompanhe o uso no painel; não habilite recursos pagos para este teste.
- Google Notícias RSS: atrasos de indexação, indisponibilidade e limites de coleta são possíveis. Não é integração direta com todos os portais.
- Qualquer pessoa com o endereço público pode consultar notícias e equipes monitoradas. Não inclua informações internas/confidenciais. Somente a chave administrativa permite alterações.
- Teste local de rotas e configuração realizado; publicação no Render, coleta externa e TV real ainda não validadas.

Documentação: https://render.com/docs/blueprint-spec
