from django import template
from django.templatetags.static import static
from django.utils.html import format_html

register = template.Library()


@register.simple_tag
def icon(name, label='', css=''):
    """A Lucide icon from learn/static/learn/icons.svg, coloured by the text around it.

    Icons sit next to a text label, so they are hidden from screen readers unless
    they stand alone, in which case pass a `label`.
    """
    classes = f'icon {css}'.strip()
    href = f"{static('learn/icons.svg')}#{name}"
    if label:
        return format_html(
            '<svg class="{}" role="img" aria-label="{}" fill="none" stroke="currentColor" stroke-linecap="round" '
            'stroke-linejoin="round"><use href="{}"/></svg>', classes, label, href)
    return format_html(
        '<svg class="{}" aria-hidden="true" fill="none" stroke="currentColor" stroke-linecap="round" '
        'stroke-linejoin="round"><use href="{}"/></svg>', classes, href)


@register.inclusion_tag('learn/_art.html')
def path_art(path):
    """The small capstone mock-up at the top of a path card."""
    from learn.languages import art_for
    return {'art': art_for(path)}


@register.inclusion_tag('learn/_practice.html')
def practice_tag(path, exercise_count=0):
    """The hands-on / hands-on soon / reading badge on a path card, from learn/languages.py."""
    from learn.languages import practice
    return {'practice': practice(path, exercise_count)}


@register.inclusion_tag('learn/_device.html')
def device_tag(path):
    """The phone / computer flag on a path card, from learn/devices.py."""
    from learn.devices import path_device
    return {'device': path_device(path), 'card': True}


@register.simple_tag
def path_device(path):
    """`{% path_device path as device %}`: level, label, needs and the parts that need a computer."""
    from learn.devices import path_device as get
    return get(path)


@register.simple_tag
def course_device(course):
    """`{% course_device course as device %}`: level, sandbox, needs and a note for one course."""
    from learn.devices import course_device as get
    return get(course)


@register.simple_tag
def project_device(path):
    from learn.devices import project_device as get
    return get(path)
