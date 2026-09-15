function requireAuth(req, res, next) {
  if (!req.session || !req.session.operator) {
    return res.redirect('/login?expired=1');
  }
  next();
}

function requireRole(...roles) {
  return (req, res, next) => {
    const operator = req.session && req.session.operator;
    if (!operator || !roles.includes(operator.role)) {
      return res.status(403).render('errors/permission_denied', {
        operator,
        requiredRoles: roles,
      });
    }
    next();
  };
}

module.exports = { requireAuth, requireRole };
