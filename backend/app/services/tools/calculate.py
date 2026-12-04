"""Safe math calculation using a restricted AST evaluator."""
import ast
import math
import operator as op

SCHEMA = {
    'type': 'function',
    'function': {
        'name': 'calculate',
        'description': (
            '执行数学计算(加减乘除、幂、取模、三角函数、对数、平方根等)。'
            '当用户问题涉及数值计算、占比、复利、单位换算时调用。'
            '支持语法示例: "(1200 * 0.15) + 500", "sqrt(288)", "log(100, 10)", "sin(pi/4)"'
        ),
        'parameters': {
            'type': 'object',
            'properties': {
                'expression': {
                    'type': 'string',
                    'description': '标准数学表达式,使用 Python 语法',
                },
            },
            'required': ['expression'],
        },
    },
}

def _safe_pow(a, b):
    # Prevent CPU/memory DoS from huge exponents like 10**999999
    if isinstance(b, (int, float)) and abs(b) > 1000:
        raise ValueError('指数过大,已拒绝以防计算 DoS')
    if isinstance(a, (int, float)) and abs(a) > 1e15 and isinstance(b, (int, float)) and b > 10:
        raise ValueError('底数过大与指数组合过大,已拒绝')
    return op.pow(a, b)


_BIN_OPS = {
    ast.Add: op.add, ast.Sub: op.sub, ast.Mult: op.mul,
    ast.Div: op.truediv, ast.FloorDiv: op.floordiv, ast.Mod: op.mod,
    ast.Pow: _safe_pow, ast.USub: op.neg, ast.UAdd: op.pos,
}
_SAFE_FUNCS = {
    'sqrt': math.sqrt, 'pow': math.pow, 'exp': math.exp, 'log': math.log,
    'log2': math.log2, 'log10': math.log10,
    'sin': math.sin, 'cos': math.cos, 'tan': math.tan,
    'asin': math.asin, 'acos': math.acos, 'atan': math.atan,
    'floor': math.floor, 'ceil': math.ceil, 'abs': abs, 'round': round,
    'min': min, 'max': max, 'sum': sum,
}
_SAFE_NAMES = {'pi': math.pi, 'e': math.e, 'tau': math.tau, 'inf': math.inf}


def _eval(node):
    if isinstance(node, ast.Constant):
        if isinstance(node.value, (int, float, complex)):
            return node.value
        raise ValueError(f'不允许的常量类型: {type(node.value).__name__}')
    if isinstance(node, ast.BinOp):
        return _BIN_OPS[type(node.op)](_eval(node.left), _eval(node.right))
    if isinstance(node, ast.UnaryOp):
        return _BIN_OPS[type(node.op)](_eval(node.operand))
    if isinstance(node, ast.Call):
        if not isinstance(node.func, ast.Name) or node.func.id not in _SAFE_FUNCS:
            raise ValueError(f'不允许的函数: {getattr(node.func, "id", "?")}')
        args = [_eval(a) for a in node.args]
        return _SAFE_FUNCS[node.func.id](*args)
    if isinstance(node, ast.Name):
        if node.id not in _SAFE_NAMES:
            raise ValueError(f'不允许的标识符: {node.id}')
        return _SAFE_NAMES[node.id]
    if isinstance(node, ast.Tuple):
        return tuple(_eval(e) for e in node.elts)
    raise ValueError(f'不允许的语法节点: {type(node).__name__}')


async def execute(expression: str) -> dict:
    try:
        tree = ast.parse(expression.strip(), mode='eval')
        value = _eval(tree.body)
        return {
            'expression': expression,
            'result': value,
            'formatted': _format(value),
        }
    except ZeroDivisionError:
        return {'expression': expression, 'error': '除以零错误'}
    except Exception as e:
        return {'expression': expression, 'error': str(e)}


def _format(v) -> str:
    if isinstance(v, float):
        if v.is_integer():
            return str(int(v))
        return f'{v:.10g}'
    return str(v)
