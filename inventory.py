import os
from collections.abc import Iterator
from contextlib import asynccontextmanager
from typing import Annotated, Literal

from fastapi import Depends, FastAPI, HTTPException, Query, Response
from pydantic import BaseModel, ConfigDict, Field, StringConstraints
from sqlalchemy import Boolean, CheckConstraint, ForeignKey, String, create_engine, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import DeclarativeBase, Mapped, Session, mapped_column


class Base(DeclarativeBase):
    pass


class Product(Base):
    __tablename__ = "products"
    __table_args__ = (CheckConstraint("stock >= 0", name="products_stock_nonnegative"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    sku: Mapped[str] = mapped_column(String(40), unique=True)
    name: Mapped[str] = mapped_column(String(120))
    stock: Mapped[int]
    active: Mapped[bool] = mapped_column(Boolean, default=True)


class Purchase(Base):
    __tablename__ = "purchases"
    __table_args__ = (CheckConstraint("quantity > 0", name="purchases_quantity_positive"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    product_id: Mapped[int] = mapped_column(ForeignKey("products.id"), index=True)
    quantity: Mapped[int]


Name = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=120)]
SKU = Annotated[str, StringConstraints(strip_whitespace=True, to_upper=True, pattern=r"^[A-Za-z0-9][A-Za-z0-9_-]{0,39}$")]
MAX_STOCK = 1_000_000_000
Stock = Annotated[int, Field(strict=True, ge=0, le=MAX_STOCK)]
Quantity = Annotated[int, Field(strict=True, gt=0, le=MAX_STOCK)]


class ProductInput(BaseModel):
    sku: SKU
    name: Name
    stock: Stock


class RenameProduct(BaseModel):
    name: Name


class ProductView(ProductInput):
    model_config = ConfigDict(from_attributes=True)
    id: int


class PurchaseInput(BaseModel):
    quantity: Quantity


class PurchaseView(BaseModel):
    id: int
    product_id: int
    quantity: int
    remaining_stock: int


def active_product(db: Session, product_id: int) -> Product:
    product = db.scalar(select(Product).where(Product.id == product_id, Product.active.is_(True)))
    if product is None:
        raise HTTPException(404, "Produto não encontrado.")
    return product


def purchase_product(db: Session, product_id: int, quantity: int) -> PurchaseView:
    with db.begin():
        # A condição e o débito acontecem na mesma operação sob concorrência.
        statement = (
            update(Product)
            .where(Product.id == product_id, Product.active.is_(True), Product.stock >= quantity)
            .values(stock=Product.stock - quantity)
            .returning(Product.stock)
        )
        remaining = db.execute(statement).scalar_one_or_none()
        if remaining is None:
            active_product(db, product_id)
            raise HTTPException(409, "Estoque insuficiente.")

        purchase = Purchase(product_id=product_id, quantity=quantity)
        db.add(purchase)
        db.flush()
        result = PurchaseView(
            id=purchase.id,
            product_id=product_id,
            quantity=quantity,
            remaining_stock=remaining,
        )
    return result


def create_app(database_url: str | None = None) -> FastAPI:
    engine = create_engine(database_url or os.getenv("DATABASE_URL", "sqlite:///inventory.sqlite"))

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        Base.metadata.create_all(engine)
        try:
            yield
        finally:
            engine.dispose()

    api = FastAPI(title="Inventory Manager", version="0.1.0", lifespan=lifespan)

    def get_db() -> Iterator[Session]:
        with Session(engine) as session:
            yield session

    Db = Annotated[Session, Depends(get_db)]

    @api.get("/health")
    def health() -> dict[str, Literal["ok"]]:
        return {"status": "ok"}

    @api.post("/products", response_model=ProductView, status_code=201)
    def create_product(data: ProductInput, db: Db) -> ProductView:
        try:
            with db.begin():
                product = Product(**data.model_dump())
                db.add(product)
                db.flush()
                result = ProductView.model_validate(product)
        except IntegrityError as error:
            raise HTTPException(409, "SKU já cadastrado.") from error
        return result

    @api.get("/products", response_model=list[ProductView])
    def list_products(
        db: Db,
        offset: Annotated[int, Query(ge=0)] = 0,
        limit: Annotated[int, Query(ge=1, le=100)] = 20,
    ) -> list[ProductView]:
        statement = (
            select(Product).where(Product.active.is_(True)).order_by(Product.id).offset(offset).limit(limit)
        )
        return [ProductView.model_validate(product) for product in db.scalars(statement)]

    @api.get("/products/{product_id}", response_model=ProductView)
    def get_product(product_id: int, db: Db) -> ProductView:
        return ProductView.model_validate(active_product(db, product_id))

    @api.patch("/products/{product_id}", response_model=ProductView)
    def rename_product(product_id: int, data: RenameProduct, db: Db) -> ProductView:
        with db.begin():
            statement = (
                update(Product)
                .where(Product.id == product_id, Product.active.is_(True))
                .values(name=data.name)
                .returning(Product)
            )
            product = db.scalar(statement)
            if product is None:
                raise HTTPException(404, "Produto não encontrado.")
            result = ProductView.model_validate(product)
        return result

    @api.delete("/products/{product_id}", status_code=204)
    def archive_product(product_id: int, db: Db) -> Response:
        with db.begin():
            statement = (
                update(Product)
                .where(Product.id == product_id, Product.active.is_(True))
                .values(active=False)
                .returning(Product.id)
            )
            if db.scalar(statement) is None:
                raise HTTPException(404, "Produto não encontrado.")
        return Response(status_code=204)

    @api.post("/products/{product_id}/restocks", response_model=ProductView)
    def restock_product(product_id: int, data: PurchaseInput, db: Db) -> ProductView:
        with db.begin():
            statement = (
                update(Product)
                .where(
                    Product.id == product_id,
                    Product.active.is_(True),
                    Product.stock <= MAX_STOCK - data.quantity,
                )
                .values(stock=Product.stock + data.quantity)
                .returning(Product)
            )
            product = db.scalar(statement)
            if product is None:
                active_product(db, product_id)
                raise HTTPException(409, "A reposição excede o limite de estoque.")
            result = ProductView.model_validate(product)
        return result

    @api.post("/products/{product_id}/purchases", response_model=PurchaseView, status_code=201)
    def buy_product(product_id: int, data: PurchaseInput, db: Db) -> PurchaseView:
        return purchase_product(db, product_id, data.quantity)

    return api


app = create_app()
