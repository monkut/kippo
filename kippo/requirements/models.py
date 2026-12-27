from collections.abc import Iterable
from typing import TYPE_CHECKING

from commons.models import TimestampedModel, UserCreatedBaseModel
from django.conf import settings
from django.core.validators import MaxValueValidator, MinValueValidator
from django.db import models
from django.db.models import Max
from django.utils.translation import gettext_lazy as _

from .definitions import AssumptionCategories, EvaluationStates

if TYPE_CHECKING:
    import uuid


def generate_display_id_number(model_class: type[models.Model], project_id: "uuid.UUID") -> int:
    """Generate the next display_id_number for a model within a project."""
    max_result = model_class.objects.filter(project_id=project_id).aggregate(max_num=Max("display_id_number"))
    return (max_result["max_num"] or 0) + 1


class EvaluationResetMixin:
    """Mixin to reset evaluation_state when title or details change."""

    pk: object
    title: str
    details: str
    evaluation_state: str

    def _maybe_reset_evaluation_state(self, *args, **kwargs) -> dict:
        """Check if title/details changed and reset evaluation_state if needed.

        Returns the (possibly modified) kwargs.
        """
        if not self.pk or getattr(self, "_skip_evaluation_reset", False):
            return kwargs
        update_fields = kwargs.get("update_fields")
        if update_fields is not None and "title" not in update_fields and "details" not in update_fields:
            return kwargs
        try:
            original = self.__class__.objects.get(pk=self.pk)  # type: ignore[attr-defined]
        except self.__class__.DoesNotExist:  # type: ignore[attr-defined]
            return kwargs
        if original.title != self.title or original.details != self.details:  # type: ignore[attr-defined]
            self.evaluation_state = EvaluationStates.UNEVALUATED.value
            if update_fields is not None and "evaluation_state" not in update_fields:
                kwargs["update_fields"] = list(update_fields) + ["evaluation_state"]
        return kwargs

    def save_evaluation_state(self, evaluation_state: str, update_fields: Iterable[str] = ()) -> None:
        """Persist an evaluation outcome, skipping the title/details reset a normal save applies."""
        self.evaluation_state = evaluation_state
        self._skip_evaluation_reset = True
        self.save(update_fields=[*update_fields, "evaluation_state", "updated_datetime"])  # type: ignore[attr-defined]


class ProjectProblemDefinition(EvaluationResetMixin, TimestampedModel):
    """Problem definitions that the project aims to solve."""

    DISPLAY_ID_PREFIX = "P"

    display_id_number = models.PositiveIntegerField(editable=False, default=0)
    project = models.ForeignKey("projects.KippoProject", on_delete=models.CASCADE)
    title = models.CharField(max_length=100)
    details = models.TextField(null=False, blank=True, default="")
    evaluation_state = models.CharField(
        choices=EvaluationStates.choices(),
        default=EvaluationStates.UNEVALUATED.value,
        max_length=20,
    )

    class Meta:
        verbose_name = _("Problem Definition")
        verbose_name_plural = _("Problem Definitions")

    @property
    def display_id(self) -> str:
        return f"{self.DISPLAY_ID_PREFIX}{self.display_id_number:02}"

    def save(self, *args, **kwargs) -> None:
        if not self.display_id_number:
            self.display_id_number = generate_display_id_number(ProjectProblemDefinition, self.project_id)
        kwargs = self._maybe_reset_evaluation_state(*args, **kwargs)
        super().save(*args, **kwargs)

    def __str__(self) -> str:
        return f"{self.display_id}: {self.title}"


class ProjectProblemDefinitionComment(UserCreatedBaseModel):
    """Comments on problem definitions with nested reply support."""

    requirement = models.ForeignKey(ProjectProblemDefinition, on_delete=models.CASCADE)
    parent_comment = models.ForeignKey("self", null=True, blank=True, default=None, on_delete=models.CASCADE)
    comment = models.TextField()
    is_resolved = models.BooleanField(default=False, help_text=_("is_resolved is only relevant for top-level comments"))

    class Meta:
        verbose_name = _("Problem Definition Comment")
        verbose_name_plural = _("Problem Definition Comments")

    def __str__(self) -> str:
        return f"Comment on {self.requirement.display_id}"


class ProjectAssumption(EvaluationResetMixin, TimestampedModel):
    """(前提条件と制約事項) Assumptions & Constraints for a project."""

    DISPLAY_ID_PREFIX = "A"

    display_id_number = models.PositiveIntegerField(editable=False, default=0)
    project = models.ForeignKey("projects.KippoProject", on_delete=models.CASCADE)
    category = models.CharField(choices=AssumptionCategories.choices(), default=AssumptionCategories.ASSUMPTION.value)
    is_internal = models.BooleanField(default=False, help_text=_("社内のみの場合設定"))
    title = models.CharField(max_length=100)
    details = models.TextField(null=False, blank=True, default="")
    evaluation_state = models.CharField(
        choices=EvaluationStates.choices(),
        default=EvaluationStates.UNEVALUATED.value,
        max_length=20,
    )

    class Meta:
        verbose_name = _("Assumption")
        verbose_name_plural = _("Assumptions")

    @property
    def display_id(self) -> str:
        return f"{self.DISPLAY_ID_PREFIX}{self.display_id_number:02}"

    def save(self, *args, **kwargs) -> None:
        if not self.display_id_number:
            self.display_id_number = generate_display_id_number(ProjectAssumption, self.project_id)
        kwargs = self._maybe_reset_evaluation_state(*args, **kwargs)
        super().save(*args, **kwargs)

    def __str__(self) -> str:
        return f"{self.display_id}: {self.title}"


class ProjectBusinessRequirementCategory(TimestampedModel):
    """Categories for organizing business requirements."""

    project = models.ForeignKey("projects.KippoProject", on_delete=models.CASCADE)
    name = models.CharField(max_length=100)

    class Meta:
        verbose_name = _("Business Requirement Category")
        verbose_name_plural = _("Business Requirement Categories")
        unique_together = ("project", "name")

    def __str__(self) -> str:
        return f"{self.project.name}: {self.name}"


class ProjectBusinessRequirement(EvaluationResetMixin, TimestampedModel):
    """Business requirements for a project."""

    DISPLAY_ID_PREFIX = "B"

    problems = models.ManyToManyField(ProjectProblemDefinition, blank=True)
    display_id_number = models.PositiveIntegerField(editable=False, default=0)
    project = models.ForeignKey("projects.KippoProject", on_delete=models.CASCADE)
    category = models.ForeignKey(ProjectBusinessRequirementCategory, on_delete=models.CASCADE)
    title = models.CharField(max_length=100)
    details = models.TextField(null=False, blank=True, default="")
    evaluation_state = models.CharField(
        choices=EvaluationStates.choices(),
        default=EvaluationStates.UNEVALUATED.value,
        max_length=20,
    )

    class Meta:
        verbose_name = _("Business Requirement")
        verbose_name_plural = _("Business Requirements")

    @property
    def display_id(self) -> str:
        return f"{self.DISPLAY_ID_PREFIX}{self.display_id_number:02}"

    def save(self, *args, **kwargs) -> None:
        if not self.display_id_number:
            self.display_id_number = generate_display_id_number(ProjectBusinessRequirement, self.project_id)
        kwargs = self._maybe_reset_evaluation_state(*args, **kwargs)
        super().save(*args, **kwargs)

    def counted_estimates(self) -> models.QuerySet:
        """Estimates of its technical requirements that count in totals (`include_in_estimate`, kippo#122)."""
        return ProjectBusinessRequirementEstimate.objects.filter(requirement__business_requirements=self, requirement__include_in_estimate=True)

    def __str__(self) -> str:
        return f"{self.display_id}: {self.title}"


class ProjectBusinessRequirementComment(UserCreatedBaseModel):
    """Comments on business requirements with nested reply support."""

    requirement = models.ForeignKey(ProjectBusinessRequirement, on_delete=models.CASCADE)
    parent_comment = models.ForeignKey("self", null=True, blank=True, default=None, on_delete=models.CASCADE)
    comment = models.TextField()
    is_resolved = models.BooleanField(default=False, help_text=_("is_resolved is only relevant for top-level comments"))

    class Meta:
        verbose_name = _("Business Requirement Comment")
        verbose_name_plural = _("Business Requirement Comments")

    def __str__(self) -> str:
        return f"Comment on {self.requirement.display_id}"


class ProjectTechnicalRequirementCategory(TimestampedModel):
    """Categories for organizing technical requirements."""

    project = models.ForeignKey("projects.KippoProject", on_delete=models.CASCADE)
    name = models.CharField(max_length=100)

    class Meta:
        verbose_name = _("Technical Requirement Category")
        verbose_name_plural = _("Technical Requirement Categories")
        unique_together = ("project", "name")

    def __str__(self) -> str:
        return f"{self.project.name}: {self.name}"


class ProjectTechnicalRequirement(EvaluationResetMixin, TimestampedModel):
    """（開発要件）Technical requirements linked to business requirements."""

    DISPLAY_ID_PREFIX = "T"

    business_requirements = models.ManyToManyField(ProjectBusinessRequirement, blank=True)
    display_id_number = models.PositiveIntegerField(editable=False, default=0)
    project = models.ForeignKey("projects.KippoProject", on_delete=models.CASCADE)
    category = models.ForeignKey(ProjectTechnicalRequirementCategory, on_delete=models.CASCADE)
    title = models.CharField(max_length=100)
    details = models.TextField(null=False, blank=True, default="")
    include_in_estimate = models.BooleanField(default=True, help_text=_("見積もり計算には、含むかどうか"))
    evaluation_state = models.CharField(
        choices=EvaluationStates.choices(),
        default=EvaluationStates.UNEVALUATED.value,
        max_length=20,
    )

    class Meta:
        verbose_name = _("Technical Requirement")
        verbose_name_plural = _("Technical Requirements")

    @property
    def display_id(self) -> str:
        return f"{self.DISPLAY_ID_PREFIX}{self.display_id_number:02}"

    def save(self, *args, **kwargs) -> None:
        if not self.display_id_number:
            self.display_id_number = generate_display_id_number(ProjectTechnicalRequirement, self.project_id)
        kwargs = self._maybe_reset_evaluation_state(*args, **kwargs)
        super().save(*args, **kwargs)

    def __str__(self) -> str:
        return f"{self.display_id}: {self.title}"


class ProjectTechnicalRequirementComment(UserCreatedBaseModel):
    """Comments on technical requirements with nested reply support."""

    requirement = models.ForeignKey(ProjectTechnicalRequirement, on_delete=models.CASCADE)
    parent_comment = models.ForeignKey("self", null=True, blank=True, default=None, on_delete=models.CASCADE)
    comment = models.TextField()

    class Meta:
        verbose_name = _("Technical Requirement Comment")
        verbose_name_plural = _("Technical Requirement Comments")

    def __str__(self) -> str:
        return f"Comment on {self.requirement.display_id}"


class ProjectBusinessRequirementEstimate(UserCreatedBaseModel):
    """Estimate for a technical requirement (days and confidence)."""

    requirement = models.OneToOneField(ProjectTechnicalRequirement, on_delete=models.CASCADE)
    days = models.FloatField(validators=[MinValueValidator(0.5), MaxValueValidator(30.0)])
    confidence = models.FloatField(validators=[MinValueValidator(0.1), MaxValueValidator(1.0)])

    class Meta:
        verbose_name = _("Requirement Estimate")
        verbose_name_plural = _("Requirement Estimates")

    @property
    def confidence_adjusted_days(self) -> float | None:
        if not self.days:
            return None
        return self.days * (1 + (1 - self.confidence))

    def __str__(self) -> str:
        return f"Estimate for {self.requirement.display_id}: {self.days} days"


class ProjectTechnicalRequirementGithubIssue(TimestampedModel):
    """Links technical requirements to GitHub issues."""

    technical_requirement = models.ForeignKey(ProjectTechnicalRequirement, on_delete=models.CASCADE)
    url = models.URLField()

    class Meta:
        verbose_name = _("Technical Requirement GitHub Issue")
        verbose_name_plural = _("Technical Requirement GitHub Issues")

    def __str__(self) -> str:
        return f"GitHub Issue for {self.technical_requirement.display_id}"


class EvaluationBase(TimestampedModel):
    """Abstract base for evaluation results."""

    evaluation_result = models.CharField(
        choices=[
            (EvaluationStates.VALID.value, EvaluationStates.VALID.value),
            (EvaluationStates.INVALID.value, EvaluationStates.INVALID.value),
        ],
        max_length=20,
    )
    feedback = models.TextField()
    suggested_title = models.CharField(max_length=100, blank=True, default="")
    suggested_details = models.TextField(blank=True, default="")
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        on_delete=models.SET_NULL,
        related_name="%(app_label)s_%(class)s_created_by",
    )

    class Meta:
        abstract = True


class ProblemDefinitionEvaluation(EvaluationBase):
    """Evaluation result for a problem definition."""

    requirement = models.ForeignKey(ProjectProblemDefinition, on_delete=models.CASCADE)

    class Meta:
        verbose_name = _("Problem Definition Evaluation")
        verbose_name_plural = _("Problem Definition Evaluations")

    def __str__(self) -> str:
        return f"Evaluation for {self.requirement.display_id}: {self.evaluation_result}"


class AssumptionEvaluation(EvaluationBase):
    """Evaluation result for an assumption."""

    requirement = models.ForeignKey(ProjectAssumption, on_delete=models.CASCADE)

    class Meta:
        verbose_name = _("Assumption Evaluation")
        verbose_name_plural = _("Assumption Evaluations")

    def __str__(self) -> str:
        return f"Evaluation for {self.requirement.display_id}: {self.evaluation_result}"


class BusinessRequirementEvaluation(EvaluationBase):
    """Evaluation result for a business requirement."""

    requirement = models.ForeignKey(ProjectBusinessRequirement, on_delete=models.CASCADE)

    class Meta:
        verbose_name = _("Business Requirement Evaluation")
        verbose_name_plural = _("Business Requirement Evaluations")

    def __str__(self) -> str:
        return f"Evaluation for {self.requirement.display_id}: {self.evaluation_result}"


class TechnicalRequirementEvaluation(EvaluationBase):
    """Evaluation result for a technical requirement."""

    requirement = models.ForeignKey(ProjectTechnicalRequirement, on_delete=models.CASCADE)

    class Meta:
        verbose_name = _("Technical Requirement Evaluation")
        verbose_name_plural = _("Technical Requirement Evaluations")

    def __str__(self) -> str:
        return f"Evaluation for {self.requirement.display_id}: {self.evaluation_result}"
