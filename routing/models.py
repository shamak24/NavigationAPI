from django.db import models


class Station(models.Model):
    """A truck stop from the fuel price file, geocoded offline to its city."""

    opis_id = models.IntegerField(unique=True)
    name = models.CharField(max_length=200)
    address = models.CharField(max_length=255)
    city = models.CharField(max_length=100)
    state = models.CharField(max_length=2, db_index=True)
    rack_id = models.IntegerField(null=True, blank=True)
    price = models.DecimalField(max_digits=7, decimal_places=4)
    lat = models.FloatField()
    lng = models.FloatField()

    class Meta:
        ordering = ["opis_id"]

    def __str__(self):
        return f"{self.name} ({self.city}, {self.state}) ${self.price}"
