import pytest
from mongoengine import Document, StringField

from pypepper.helper.db import mongodb

pytestmark = pytest.mark.requires_mongodb


class Animals(Document):
    name = StringField(max_length=128, required=True)
    color = StringField(max_length=32, required=False)
    meta = {"collection": "animals"}


def test_connect():
    from mongoengine.connection import ConnectionFailure, get_connection

    mongodb.connect(mongodb.Config(uri="mongodb://test:test@localhost:27017/test"))
    try:
        assert get_connection() is not None
        assert mongodb.ping() is True
    finally:
        mongodb.close()
    with pytest.raises(ConnectionFailure):
        get_connection()


def test_all():
    mongodb.connect(mongodb.Config(uri="mongodb://test:test@localhost:27017/test"))
    try:
        Animals.objects().delete()

        cat1 = Animals(name="cat", color="white")
        cat2 = Animals(name="cat", color="black")
        cat3 = Animals(name="cat", color="yellow")
        dog1 = Animals(name="dog", color="pink")

        cat1.save()
        cat2.save()
        cat3.save()
        dog1.save()

        assert Animals.objects().count() == 4

        for animal in Animals.objects(color="white"):
            animal.color = "pink"
            animal.save()

        assert Animals.objects(name="cat").count() == 3
        assert Animals.objects(color="pink").count() == 2

        cat2.color = "white"
        cat2.save()
        assert Animals.objects(color="white").count() == 1

        cat1.delete()
        assert Animals.objects(id=cat1.id).count() == 0

        Animals.objects(name="cat").delete()
        assert Animals.objects(name="cat").count() == 0
        assert Animals.objects(name="dog").count() == 1

        Animals.objects().delete()
        assert Animals.objects().count() == 0

        # Deleting an already-removed document is safe / leaves count 0.
        cat3.delete()
        assert Animals.objects().count() == 0
    finally:
        Animals.objects().delete()
        mongodb.close()


if __name__ == "__main__":
    pytest.main()
