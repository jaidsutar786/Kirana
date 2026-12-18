from django.db import models

from core.models import UUIDModel


class BusinessBranch(UUIDModel):
    business = models.ForeignKey(
        "businesses.Business",
        on_delete=models.CASCADE,
        related_name="branches",
    )
    branch_name = models.CharField(max_length=160)
    branch_code = models.CharField(max_length=40)
    address = models.TextField()
    contact_number = models.CharField(max_length=30)
    is_active = models.BooleanField(default=True, db_index=True)

    class Meta:
        ordering = ["branch_name"]
        constraints = [
            models.UniqueConstraint(
                fields=["business", "branch_code"],
                name="branches_unique_business_code",
            ),
        ]
        indexes = [
            models.Index(fields=["business", "is_active"], name="branches_business_active_idx"),
        ]

    def save(self, *args, **kwargs):
        self.branch_name = self.branch_name.strip()
        self.branch_code = self.branch_code.strip().upper()
        super().save(*args, **kwargs)

    def __str__(self):
        return f"{self.business.business_name} - {self.branch_name}"
