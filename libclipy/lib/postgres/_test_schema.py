import pytest
from cli import Venv
from .schema import Table, FieldObject, Bigint, Text, NULL

pytestmark = pytest.mark.timeout(5)

__venv__ = Venv('libclipy.cli_testing::test', req='psycopg[binary,pool]')


class Tag(FieldObject):
    ''' A minimal FieldObject, like Caps: a descriptor on the Table class, and the wrapper stored on a record '''
    pg_type = 'TEXT'

    def to_db(self, record):
        return f'tag:{self.value}'


class Rec(Table):
    id = Bigint(key='auto')
    tag = Tag()
    other = Bigint(nullable=True)


class FakeDb():
    def __init__(self, rows=()):
        self.calls, self.rows = [], list(rows)

    async def execute(self, cmd, params=()):
        self.calls.append((cmd, params))
        return self

    async def fetchone(self):
        return self.rows[0] if self.rows else None


# ---------------------------------------------------------------- the Table class

def test_fields_are_collected_in_declaration_order():
    assert list(Rec.fields) == ['id', 'tag', 'other']
    assert [f.name for f in Rec.fields.values()] == ['id', 'tag', 'other']


def test_only_FieldObjects_stay_on_the_class():
    assert 'tag' in Rec.__dict__ and Rec.__dict__['tag'] is Rec.fields['tag']
    assert 'id' not in Rec.__dict__ and 'other' not in Rec.__dict__     # plain fields are ordinary instance attributes


def test_class_level_access_returns_the_descriptor():
    ''' The normal descriptor protocol: Rec.tag is the descriptor.  (hasattr/inspect/help all rely on this) '''
    assert Rec.tag is Rec.fields['tag']


def test_table_sql():
    assert str(Rec) == 'CREATE TABLE Rec (id BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY NOT NULL,tag TEXT NOT NULL,other BIGINT)'


def test_field_repr():
    assert repr(Rec.fields['tag']) == 'Tag<TEXT>'               # a field on the table
    assert repr(Rec.fields['id']) == 'Bigint<BIGINT>'
    assert repr(Text(max_len=5)) == 'Text<VARCHAR(5)>'


def test_field_value_repr():
    assert repr(Tag('x')) == "Tag('x')"                         # a value on a record
    assert repr(Tag('')) == "Tag('')"                           # falsy values are still values
    assert repr(Rec(tag='x').tag) == "Tag('x')"


# ---------------------------------------------------------------- FieldObject as a descriptor

def test_set_wraps_the_value():
    r = Rec()
    r.tag = 'x'
    assert isinstance(r.tag, Tag) and r.tag.value == 'x'
    assert r.__dict__['tag'] is r.tag


def test_set_unwraps_and_rewraps_a_FieldObject():
    original = Tag('x')
    r = Rec()
    r.tag = original
    assert isinstance(r.tag, Tag) and r.tag.value == 'x'
    assert r.tag is not original


@pytest.mark.parametrize('v', [None, NULL])
def test_set_None_or_NULL_is_stored_as_is(v):
    r = Rec(tag='x')
    r.tag = v
    assert r.tag is v


def test_get_unset_raises_AttributeError_naming_the_field():
    with pytest.raises(AttributeError, match='tag'): Rec().tag


def test_delete():
    r = Rec(tag='x')
    del r.tag
    assert 'tag' not in r.__dict__
    with pytest.raises(AttributeError): del r.tag


def test_records_do_not_share_values():
    a, b = Rec(tag='a'), Rec(tag='b')
    assert a.tag.value == 'a' and b.tag.value == 'b'


# ---------------------------------------------------------------- Table records

def test_kwargs_skip_None_but_keep_NULL():
    assert Rec(other=None).bound() == []
    assert Rec(other=NULL).bound() == ['other']
    assert Rec(other=0).bound() == ['other']                # falsy is not the same as unset


def test_bound_is_in_field_order_not_assignment_order():
    r = Rec()
    r.tag = 'x'
    r.id = 1
    assert r.bound() == ['id', 'tag']


def test_record_from_a_row():
    r = Rec(1, 'x', None, fields=('id', 'tag', 'other'))
    assert r.id == 1 and isinstance(r.tag, Tag) and r.tag.value == 'x'
    assert r.other is NULL                                  # a database NULL is explicit, unlike an unset field
    assert r.bound() == ['id', 'tag', 'other']


def test_record_from_a_row_with_selected_fields():
    r = Rec('x', fields=('tag',))
    assert r.bound() == ['tag'] and r.tag.value == 'x'


def test_to_db():
    assert Rec(tag='x').to_db('tag') == ('tag:x',)          # FieldObject values convert themselves
    assert Rec(other=5).to_db('other') == (5,)              # plain values pass through their Field
    assert Rec().to_db('tag', 'other') == (None, None)      # unset
    assert Rec(other=NULL).to_db('other') == (None,)
    assert Rec(id=1, tag='x').to_db() == (1, 'tag:x', None) # all fields, in field order


@pytest.mark.asyncio()
async def test_insert():
    db = FakeDb()
    await Rec(tag='x', other=NULL).insert(db)
    assert db.calls == [('INSERT INTO Rec (tag,other) VALUES (%s,%s)', ('tag:x', None))]


@pytest.mark.asyncio()
async def test_update():
    db = FakeDb()
    await Rec(tag='y').update(db, where='id=%s', values=(1,))
    assert db.calls == [('UPDATE Rec SET tag=%s WHERE id=%s', ('tag:y', 1))]


@pytest.mark.asyncio()
async def test_update_defaults_to_the_record_id():
    db = FakeDb()
    await Rec(id=7, tag='y').update(db)
    assert db.calls == [('UPDATE Rec SET id=%s, tag=%s WHERE id=%s', (7, 'tag:y', 7))]


@pytest.mark.asyncio()
async def test_select_one():
    db = FakeDb(rows=[(1, 'x', None)])
    r = await Rec.select_one(db, where='id=%s', values=(1,), record=True)
    assert db.calls == [('SELECT id, tag, other FROM Rec WHERE id=%s', (1,))]
    assert r.id == 1 and r.tag.value == 'x' and r.other is NULL
    assert await Rec.select_one(FakeDb(rows=[(1, 'x', None)]), where='id=%s', values=(1,)) == (1, 'x', None)


@pytest.mark.asyncio()
async def test_select_one_without_a_match():
    assert await Rec.select_one(FakeDb(), where='id=%s', values=(1,), record=True) is None
