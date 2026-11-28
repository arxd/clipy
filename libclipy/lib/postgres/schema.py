import base64, re
from datetime import datetime, timezone
from psycopg.types.json import Jsonb as psycopg_Jsonb

NULL = type('NULL', tuple(), {'to_db':lambda *_: None, '__repr__':lambda _:'NULL', '__bool__':lambda _:False, '__reduce__':lambda _:'NULL'})()


class MetaTable(type):
    def __str__(self):
        return ''.join(self.sql_lines())
    
    def __repr__(self):
        return '\n'.join(self.sql_lines())

    def sql_lines(self):
        l = [f'CREATE TABLE {self.__name__} ('] + [f"{' '.join(f.sql())}," for f in self.fields.values()] + [')']
        pk = [f.name for f in self.fields.values() if f.key == 'joint_primary']
        if pk:
            l.insert(-1, f"PRIMARY KEY ({', '.join(pk)})")
        else:
            l[-2] = l[-2][:-1] # remove last comma
        return l



class Table(metaclass=MetaTable):
    ''' A subclass of Table represents an SQL table, and an instancee is a record of that table.
    
    When used as a record instance, the field values are stored in the instance's __dict__ like normal.
    It is possible to set only some of the fields.
    If a field is `None` or absent from __dict__ then it is ignored in queries.

    Use NULL instead of None to explicitly set a null value in the database.
    '''
    b32_encode = bytes.maketrans(b'ABCDEFGHIJKLMNOPQRSTUVWXYZ234567', b'abcdefghijkmnpqrstuvwxyz23456789')
    b32_decode = bytes.maketrans(b'abcdefghijkmnpqrstuvwxyz23456789', b'ABCDEFGHIJKLMNOPQRSTUVWXYZ234567')

    def __init_subclass__(self, **kwargs):
        self.fields = {k:v for k,v in self.__dict__.items() if isinstance(v, Field)}
        for k,v in self.fields.items():
            v.name = k
            if not isinstance(v, FieldObject): delattr(self, k)


    @classmethod
    async def select(self, db, *fields, where=None, values=tuple()):
        cmd = "SELECT " + ', '.join(fields or self.fields) + f' FROM {self.__name__}'
        if where: cmd += f' WHERE {where}'
        return await db.execute(cmd, values)


    @classmethod
    async def select_one(self, db, *fields, record=False, **kwargs):
        if not fields: fields = self.fields
        row = await (await self.select(db, *fields, **kwargs)).fetchone()
        return row and (self(*row, fields=fields) if record else row)


    @classmethod
    async def create_table(self, db):
        await db.execute(str(self))


# An instance of a Table is a record object

    def __init__(self, *values, **kwargs):
        if values:
            fields = kwargs.get('fields', self.fields)
            if len(values) > len(fields): raise ValueError("Too many values for " + type(self).__name__)
            kwargs = {k:(NULL if (v:=values[i]) is None else v) for i,k in enumerate(fields)}
        for k, v in kwargs.items():
            if v is not None: setattr(self, k, v)


    def to_db(self, *fields):
        def _v(f):
            v = self.__dict__.get(f, NULL)
            if hasattr(v, 'to_db'): return v.to_db(self)
            return self.fields[f].to_db(self, v)
        return tuple(_v(f) for f in (fields or self.fields))


    def bound(self):
        ''' Returns a list of fields that have been set on this object ignoring missing field values or `None` values.
        '''
        return [k for k in self.fields if self.__dict__.get(k) is not None]


    async def update(self, db, *, where=None, values=None):
        fields = self.bound()
        if where is None: where, values = 'id=%s', (self.id,)
        cmd = f"UPDATE {type(self).__name__} SET {', '.join(f'{f}=%s' for f in fields)} WHERE {where}"
        return await db.execute(cmd, (*self.to_db(*fields), *values))


    async def insert(self, db):
        fields = self.bound()
        cmd = f"INSERT INTO {type(self).__name__} ({','.join(fields)}) VALUES ({','.join(['%s']*len(fields))})"
        return await db.execute(cmd, self.to_db(*fields))


    def id_to_b32(self):
        ''' Return an encrypted base32 ID for clients
        '''
        from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes 
        enc = Cipher(algorithms.AES(type(self).client_id_key.v), modes.ECB()).encryptor()
        raw = enc.update(self.id.to_bytes(8, 'big', signed=True) + b'\x00\x00\x00\x00\x00\x00\x00\x00') + enc.finalize()
        return base64.b32encode(raw).translate(Table.b32_encode)[:13].decode('ascii')


    def id_from_b32(self, b32_id):
        ''' Set self.id from the client-supplied base32 ID
        '''
        from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes 
        raw = base64.b32decode(b32_id.encode('ascii').translate(Table.b32_decode)+b'===')
        if len(raw) != 16: raise ValueError("Bad Token")
        decrypt = Cipher(algorithms.AES(type(self).client_id_key.v), modes.ECB()).decryptor()
        plain = decrypt.update(raw) + decrypt.finalize()
        if plain[8:] != b'\x00\x00\x00\x00\x00\x00\x00\x00': raise ValueError("Bad Token") 
        return int.from_bytes(plain[:8], 'big', signed=True)



class Field():
    ''' This represents a field in a table.
    
    Instances of subclasses of Field are associated with their self.name in the Table.fields dictionary.
    If you subclass `FieldObject` then the instance *also* acts as a value that is set on the Table instance (record)

    '''
    def __init__(self, *value, **kwargs):
        if value: # We are being used as a field value (FieldObject)
            self.value = self.cast(value[0])
        else: # We are being used as a field type
            kv = dict(key=None, foreign_key=None, nullable=False, doc='')
            kv.update(kwargs)
            for k,v in kv.items(): setattr(self, k, v)

    
    def sql(self):
        parts = [self.name, self.pg_type]
        if self.key == 'primary': parts.append('PRIMARY KEY')
        elif self.key == 'auto': parts.append('GENERATED ALWAYS AS IDENTITY PRIMARY KEY')
        elif self.key == 'unique': parts.append('UNIQUE')
        if self.foreign_key is not None: parts.append(f'REFERENCES {self.foreign_key}')
        return parts + ['NOT NULL']*(not self.nullable)


    def to_db(self, record, v):
        if self.nullable and v is NULL: raise ValueError(f"Trying to set NULL on: {self}")
        return v


    def __repr__(self):
        if 'value' in self.__dict__: return f"{type(self).__name__}({self.value!r})"
        return f"{type(self).__name__}<{self.pg_type}>"



class FieldObject(Field):
    ''' This represents a field in a table *AND* a field value.
    '''
    
    def __set__(self, record, value):
        record.__dict__[self.name] = value if value is None or value is NULL else type(self)(value)


    def __get__(self, record, cls=None):
        if record is None: return self
        if self.name not in record.__dict__: raise AttributeError(f"Field {self.name} is not set on the {type(record).__name__} record")
        return record.__dict__[self.name]


    def __delete__(self, record):
        if self.name not in record.__dict__: raise AttributeError(f"Field {self.name} is not set on the {type(record).__name__} record")
        del record.__dict__[self.name]
    

    def cast(self, v):
        return v.value if isinstance(v, type(self)) else v



class Bytes(Field):
    pg_type = 'bytea'


class Bigint(Field):
    pg_type = 'BIGINT'


class Jsonb(Field):
    pg_type = 'JSONB'
    def to_db(self, record, v):
        return psycopg_Jsonb(super().to_db(record, v))


class Time(Field):
    pg_type = 'TIMESTAMPTZ'


class Bool(Field):
    pg_type = 'BOOL'


class Text(Field):
    def __init__(self, *, max_len=0, **kwargs):
        super().__init__(**kwargs)
        self.max_len = max_len

    @property
    def pg_type(self):
        return f'VARCHAR({self.max_len})' if self.max_len else 'TEXT'


class Username(Field):
    pg_type = 'VARCHAR(254)'
    # Allows Unicode word chars (\w = letters across all languages + digits + _),
    # and common punctuation, while blocking all invisible/control chars
    RE = re.compile(r"^(?!.*[\x00-\x1f\x7f-\x9f\u200b-\u200f\u202a-\u202e\u2060\ufeff])[\w.,'\"!?()\-・、。！？]+$")
    
    def to_db(self, record, v):
        if not Username.RE.match(v): raise ValueError(f"Invalid name")
        return v
