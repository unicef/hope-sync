from django.db import models


class Nation(models.Model):
    remote_ref = models.CharField(max_length=36, unique=True)
    name = models.CharField(max_length=100)
    alpha2 = models.CharField(max_length=2, unique=True)

    def __str__(self) -> str:
        return self.name


class Category(models.Model):
    remote_ref = models.CharField(max_length=36, unique=True)
    label = models.CharField(max_length=100)

    def __str__(self) -> str:
        return self.label


class Branch(models.Model):
    remote_ref = models.CharField(max_length=36, unique=True)
    title = models.CharField(max_length=100)
    short_code = models.CharField(max_length=10, unique=True)
    active = models.BooleanField(default=True)
    nations = models.ManyToManyField(Nation, blank=True, related_name="branches")

    def __str__(self) -> str:
        return self.title


class Project(models.Model):
    remote_ref = models.CharField(max_length=36, unique=True)
    title = models.CharField(max_length=100)
    status = models.CharField(max_length=20)
    budget = models.IntegerField(null=True)
    branch = models.ForeignKey(Branch, on_delete=models.CASCADE)
    category = models.ForeignKey(Category, null=True, on_delete=models.SET_NULL)
    created_hook_ran = models.BooleanField(default=False)

    def __str__(self) -> str:
        return self.title


class Node(models.Model):
    remote_ref = models.CharField(max_length=36, unique=True)
    name = models.CharField(max_length=100)
    parent = models.ForeignKey("self", null=True, on_delete=models.SET_NULL, related_name="children")
    extras = models.JSONField(default=dict)

    def __str__(self) -> str:
        return self.name
