import os
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Barrier

from fastapi import HTTPException
from sqlalchemy import create_engine, event, func, select
from sqlalchemy.orm import Session

from inventory import Base, Product, Purchase, purchase_product


class InventoryTransactionsTest(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        sqlite_url = f"sqlite:///{(Path(directory.name) / 'test.sqlite').as_posix()}"
        self.engine = create_engine(os.getenv("TEST_DATABASE_URL", sqlite_url))
        self.addCleanup(self.engine.dispose)
        Base.metadata.create_all(self.engine)
        with Session(self.engine) as db, db.begin():
            product = Product(sku="DEMO-001", name="Teclado", stock=1)
            db.add(product)
            db.flush()
            self.product_id = product.id
        self.addCleanup(self.clean_records)

    def clean_records(self):
        with Session(self.engine) as db, db.begin():
            product = db.get(Product, self.product_id)
            for purchase in db.scalars(select(Purchase).where(Purchase.product_id == self.product_id)):
                db.delete(purchase)
            db.flush()
            if product is not None:
                db.delete(product)

    def snapshot(self) -> tuple[int, int]:
        with Session(self.engine) as db:
            product = db.get(Product, self.product_id)
            number = db.scalar(select(func.count()).select_from(Purchase).where(Purchase.product_id == self.product_id))
            return product.stock, number

    def test_two_simultaneous_purchases_approve_only_one(self):
        ready = Barrier(2, timeout=10)

        def buy() -> int:
            with Session(self.engine) as db:
                ready.wait()
                try:
                    purchase_product(db, self.product_id, 1)
                except HTTPException as error:
                    return error.status_code
                return 201

        with ThreadPoolExecutor(max_workers=2) as pool:
            attempts = list(pool.map(lambda _: buy(), range(2)))

        self.assertCountEqual(attempts, [201, 409])
        self.assertEqual(self.snapshot(), (0, 1))

    def test_insert_failure_rolls_back_stock_debit(self):
        def interrupt_insert(*_args):
            raise RuntimeError("Falha simulada ao gravar a compra")

        event.listen(Purchase, "before_insert", interrupt_insert)
        self.addCleanup(event.remove, Purchase, "before_insert", interrupt_insert)

        with Session(self.engine) as db, self.assertRaisesRegex(RuntimeError, "Falha simulada"):
            purchase_product(db, self.product_id, 1)

        self.assertEqual(self.snapshot(), (1, 0))

    def test_rejected_purchase_does_not_modify_database(self):
        with Session(self.engine) as db, self.assertRaises(HTTPException) as error:
            purchase_product(db, self.product_id, 2)

        self.assertEqual(error.exception.status_code, 409)
        self.assertEqual(self.snapshot(), (1, 0))
