# Inventory Manager

API de estoque em Python com FastAPI, SQLAlchemy e PostgreSQL. Quando duas compras disputam a última unidade, uma é aprovada, a outra recebe HTTP `409` e o estoque termina em zero.

[Testes no GitHub Actions](https://github.com/TrabalhoGh/inventory-manager/actions)

## A última unidade em disputa

Imagine um teclado com **1 unidade** disponível. Dois pedidos de uma unidade chegam juntos.

```mermaid
flowchart TD
    Stock["Teclado · 1 unidade"] --> Race["Dois pedidos simultâneos"]
    Race --> Accepted["Uma compra registrada · HTTP 201"]
    Race --> Rejected["Outro pedido rejeitado · HTTP 409"]
    Accepted --> End["Estoque final · 0 unidades · 1 compra"]
    Rejected --> End
```

| Ação | Resposta da API | Estoque |
| --- | --- | ---: |
| Cadastrar o teclado | Produto criado | 1 |
| Comprar a última unidade | `201` · compra registrada | 0 |
| Tentar outra compra | `409` · estoque insuficiente | 0 |
| Fazer uma reposição de duas unidades | Reposição confirmada | 2 |

[Executar localmente](#executar-no-windows) · [Reproduzir a compra](#demonstrar-a-compra) · [Ver os testes](#rodar-os-testes)

## Executar no Windows

Instale Python 3.14 e abra o PowerShell na pasta do projeto.

```powershell
py -3.14 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe -m uvicorn inventory:app --host 127.0.0.1 --port 8000
```

Abra o [Swagger](http://127.0.0.1:8000/docs). Por padrão, as tabelas são criadas em um arquivo SQLite. Para usar PostgreSQL com Docker Desktop, após instalar as dependências execute:

```powershell
docker compose up -d --wait
$env:DATABASE_URL = 'postgresql+psycopg://inventory:inventory_local@127.0.0.1:55432/inventory'
.\.venv\Scripts\python.exe -m uvicorn inventory:app --host 127.0.0.1 --port 8000
```

## Demonstrar a compra

1. Em `POST /products`, cadastre `{"sku":"TEC-001","name":"Teclado","stock":1}` e anote o `id`.
2. Em `POST /products/{product_id}/purchases`, envie `{"quantity":1}`. A resposta é HTTP `201` com `remaining_stock: 0`.
3. Repita o pedido. A API devolve HTTP `409` e preserva o estoque em zero.
4. Em `POST /products/{product_id}/restocks`, envie `{"quantity":2}` para repor duas unidades.

A API também lista, consulta, renomeia e arquiva produtos. O arquivamento preserva as compras e mantém o SKU reservado.

## Como a transação funciona

```mermaid
flowchart TD
    Req["Solicitação de compra"] --> Update["Atualização condicional do estoque"]
    Update -->|Estoque suficiente| Save["Grava a compra"]
    Update -->|Estoque insuficiente| Reject["HTTP 409"]
    Save -->|Sucesso| Commit["Confirma compra e débito"]
    Save -->|Falha| Rollback["Reverte o débito"]
```

O banco baixa o estoque com um `UPDATE` condicionado à quantidade disponível. O débito e a gravação da compra fazem parte da mesma transação.

## Rodar os testes

```powershell
.\.venv\Scripts\python.exe -m unittest discover -s tests -v
```

A suíte testa a disputa simultânea pela última unidade, a rejeição de um pedido acima do estoque e o rollback quando a gravação da compra falha. Com `TEST_DATABASE_URL` apontando para um banco de testes dedicado, o mesmo comando usa PostgreSQL. O workflow executa a suíte nos dois bancos.

Este MVP usa o Swagger como interface local. O ambiente de produção precisa de autenticação antes de expor a API.
